#!/usr/bin/env python3
import csv
import logging
import json
import os
import boto3
from typing import Dict, List, Any, Optional
from io import StringIO

# Configure logging for Lambda (CloudWatch)
logger = logging.getLogger()
logger.setLevel(logging.INFO)

class FAADataAPI:
    """API handler for serving FAA aircraft data from S3."""
    
    def __init__(self, config: dict):
        """Initialize the API handler."""
        self.config = config
        self.s3_bucket = config.get('s3_bucket', os.environ.get('S3_BUCKET', 'faa-data-bucket-new'))
        self.s3_transformed_prefix = config.get('s3_transformed_prefix', 'data/transformed')
        
        # Initialize S3 client
        self.s3_client = boto3.client('s3')
        
        # Cache for CSV data (Lambda container reuse)
        self._csv_cache = None
        self._cache_timestamp = None
        self._cached_s3_key = None
        
        logger.info(f"FAA Data API initialized for S3 bucket: {self.s3_bucket}")
    
    def get_latest_transformed_csv(self) -> Optional[str]:
        """Get the latest transformed CSV file from S3."""
        try:
            # One listing call returns at most 1,000 keys, oldest names first, so read every page.
            paginator = self.s3_client.get_paginator('list_objects_v2')
            objects = [
                obj
                for page in paginator.paginate(Bucket=self.s3_bucket, Prefix=self.s3_transformed_prefix)
                for obj in page.get('Contents', [])
            ]
            
            if not objects:
                logger.warning("No transformed CSV files found")
                return None
            
            # Find CSV files and get the latest one
            csv_files = []
            for obj in objects:
                key = obj['Key']
                if key.endswith('.csv'):
                    csv_files.append({
                        'key': key,
                        'last_modified': obj['LastModified']
                    })
            
            if not csv_files:
                logger.warning("No CSV files found in transformed directory")
                return None
            
            # Sort by last modified (newest first)
            csv_files.sort(key=lambda x: x['last_modified'], reverse=True)
            latest_csv = csv_files[0]['key']
            
            logger.info(f"Latest transformed CSV: {latest_csv}")
            return latest_csv
            
        except Exception as e:
            logger.error(f"Error finding latest CSV: {e}")
            return None
    
    def read_csv_from_s3(self, s3_key: str) -> List[Dict]:
        """Read CSV data from S3 and parse into list of dictionaries."""
        try:
            # Check cache first (Lambda container reuse)
            if self._csv_cache and self._cache_timestamp and self._cached_s3_key == s3_key:
                logger.info("Using cached CSV data")
                return self._csv_cache
            
            logger.info(f"Reading CSV from S3: {s3_key}")
            
            # Download CSV content
            response = self.s3_client.get_object(Bucket=self.s3_bucket, Key=s3_key)
            csv_content = response['Body'].read().decode('utf-8', errors='ignore')
            
            # Parse CSV
            records = []
            csv_buffer = StringIO(csv_content)
            csv_reader = csv.DictReader(csv_buffer)
            
            for row in csv_reader:
                # Clean the record (remove None values, convert to strings)
                clean_row = {}
                for key, value in row.items():
                    if value is None:
                        clean_row[key] = ''
                    else:
                        clean_row[key] = str(value).strip()
                records.append(clean_row)
            
            # Cache the data
            self._csv_cache = records
            self._cache_timestamp = os.environ.get('AWS_LAMBDA_REQUEST_ID', 'no-request-id')
            self._cached_s3_key = s3_key
            
            logger.info(f"Successfully parsed {len(records)} records from CSV")
            return records
            
        except Exception as e:
            logger.error(f"Error reading CSV from S3: {e}")
            return []
    
    def get_all_aircrafts(self, page: int = 1, page_size: int = 100, filters: Dict = None) -> Dict[str, Any]:
        """Get all aircraft records with pagination and filtering."""
        try:
            # Get latest CSV
            latest_csv = self.get_latest_transformed_csv()
            if not latest_csv:
                return {
                    'error': 'No transformed data found. Run the data transformer first.',
                    'status': 'no_data'
                }
            
            # Read CSV data
            records = self.read_csv_from_s3(latest_csv)
            if not records:
                return {
                    'error': 'No aircraft records found in data.',
                    'status': 'no_records'
                }
            
            # Apply filters if provided
            if filters:
                records = self.apply_filters(records, filters)
            
            # Calculate pagination
            total_records = len(records)
            if page_size < 1:
                page_size = 100

            total_pages = (total_records + page_size - 1) // page_size if total_records else 0
            
            # Validate page number
            if page < 1:
                page = 1
            if total_pages and page > total_pages:
                page = total_pages
            
            # Get page data
            start_idx = (page - 1) * page_size
            end_idx = start_idx + page_size
            page_records = records[start_idx:end_idx]
            
            return {
                'status': 'success',
                'data': {
                    'aircrafts': page_records,
                    'pagination': {
                        'page': page,
                        'page_size': page_size,
                        'total_records': total_records,
                        'total_pages': total_pages,
                        'has_next': page < total_pages,
                        'has_previous': page > 1
                    }
                }
            }
            
        except Exception as e:
            logger.error(f"Error getting all aircrafts: {e}")
            return {
                'error': f'Failed to retrieve aircraft data: {str(e)}',
                'status': 'error'
            }
    
    def get_aircraft_by_id(self, aircraft_id: str, id_field: str = 'n_number') -> Dict[str, Any]:
        """Get a single aircraft record by ID."""
        try:
            # Get latest CSV
            latest_csv = self.get_latest_transformed_csv()
            if not latest_csv:
                return {
                    'error': 'No transformed data found. Run the data transformer first.',
                    'status': 'no_data'
                }
            
            # Read CSV data
            records = self.read_csv_from_s3(latest_csv)
            if not records:
                return {
                    'error': 'No aircraft records found in data.',
                    'status': 'no_records'
                }
            
            # Find the aircraft by ID
            aircraft = None
            for record in records:
                if record.get(id_field, '').strip() == aircraft_id.strip():
                    aircraft = record
                    break
            
            if not aircraft:
                return {
                    'error': f'Aircraft with {id_field} "{aircraft_id}" not found.',
                    'status': 'not_found'
                }
            
            return {
                'status': 'success',
                'data': {
                    'aircraft': aircraft
                }
            }
            
        except Exception as e:
            logger.error(f"Error getting aircraft by ID: {e}")
            return {
                'error': f'Failed to retrieve aircraft data: {str(e)}',
                'status': 'error'
            }
    
    def apply_filters(self, records: List[Dict], filters: Dict) -> List[Dict]:
        """Apply filters to records."""
        filtered_records = records
        
        for field, value in filters.items():
            if not value:
                continue
                
            # Case-insensitive search
            value_lower = str(value).lower()
            filtered_records = [
                record for record in filtered_records
                if field in record and value_lower in str(record[field]).lower()
            ]
        
        return filtered_records
    
    def search_aircrafts(self, query: str, fields: List[str] = None) -> Dict[str, Any]:
        """Search aircraft records by query string across multiple fields."""
        try:
            # Get latest CSV
            latest_csv = self.get_latest_transformed_csv()
            if not latest_csv:
                return {
                    'error': 'No transformed data found. Run the data transformer first.',
                    'status': 'no_data'
                }
            
            # Read CSV data
            records = self.read_csv_from_s3(latest_csv)
            if not records:
                return {
                    'error': 'No aircraft records found in data.',
                    'status': 'no_records'
                }
            
            # Default search fields
            if not fields:
                fields = ['n_number', 'make', 'model', 'name', 'city', 'state']
            
            # Search across specified fields
            query_lower = query.lower()
            search_results = []
            
            for record in records:
                for field in fields:
                    if field in record:
                        field_value = str(record[field]).lower()
                        if query_lower in field_value:
                            search_results.append(record)
                            break  
            
            return {
                'status': 'success',
                'data': {
                    'aircrafts': search_results,
                    'query': query,
                    'search_fields': fields,
                    'total_results': len(search_results)
                }
            }
            
        except Exception as e:
            logger.error(f"Error searching aircrafts: {e}")
            return {
                'error': f'Failed to search aircraft data: {str(e)}',
                'status': 'error'
            }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Lambda handler function for FAA Data API."""
    logger.info("Lambda function triggered for API request")
    logger.info(f"Full Event: {json.dumps(event, indent=2)}")
    
    try:
        # Load configuration from environment variables
        config = {
            's3_bucket': os.environ.get('S3_BUCKET'),
            's3_transformed_prefix': os.environ.get('S3_TRANSFORMED_PREFIX', 'data/transformed')
        }
        
        # Validate required configuration
        if not config['s3_bucket']:
            return {
                'statusCode': 500,
                'body': json.dumps({
                    'error': 'S3_BUCKET environment variable is required'
                })
            }
        
        # Parse API Gateway event (REST API v1 or HTTP API v2)
        http_method = event.get('httpMethod') or event.get('requestContext', {}).get('http', {}).get('method', 'GET')
        path = event.get('path') or event.get('rawPath') or ''
        query_params = event.get('queryStringParameters', {}) or {}
        path_params = event.get('pathParameters', {}) or {}
        
        # Debug: Log everything to see what we're getting
        logger.info(f"HTTP Method: {http_method}")
        logger.info(f"Path: '{path}' (length: {len(path)})")
        logger.info(f"Query Parameters: {query_params}")
        logger.info(f"Path Parameters: {path_params}")
        logger.info(f"Raw path from event: {event.get('path')}")
        logger.info(f"All event keys: {list(event.keys())}")
        
        # Handle empty path case
        if not path or path == '':
            # Try to get path from other possible locations
            path = event.get('rawPath', '') or event.get('requestContext', {}).get('path', '') or ''
            logger.info(f"Path after fallback: '{path}'")

        # Normalize path so route matching is consistent.
        if path and path != '/':
            path = path.rstrip('/')
        
        # Initialize API handler
        api_handler = FAADataAPI(config)
        
        # Route the request with flexible path matching
        if http_method == 'GET':
            if path in ['/aircrafts', 'aircrafts']:
                # GET /aircrafts - handle pagination and filters
                try:
                    page = int(query_params.get('page', 1))
                except (TypeError, ValueError):
                    page = 1

                try:
                    page_size = int(query_params.get('page_size', 100))
                except (TypeError, ValueError):
                    page_size = 100
                
                # Handle filters
                filters = {}
                for key, value in query_params.items():
                    if key not in ['page', 'page_size'] and value:
                        filters[key] = value
                
                result = api_handler.get_all_aircrafts(page=page, page_size=page_size, filters=filters)
                
            elif path.startswith('/aircrafts/') or path.startswith('aircrafts/'):
                # GET /aircrafts/{id} - extract ID manually
                aircraft_id = path_params.get('id') or path.split('/')[-1]
                id_field = query_params.get('id_field', 'n_number')
                result = api_handler.get_aircraft_by_id(aircraft_id, id_field)
                
            elif path in ['/search', 'search']:
                # GET /search?q=query
                query = query_params.get('q', '')
                fields = query_params.get('fields', '').split(',') if query_params.get('fields') else None
                result = api_handler.search_aircrafts(query, fields)
                
            else:
                result = {
                    'error': f'Invalid endpoint: "{path}". Available endpoints: /aircrafts, /aircrafts/{{id}}, /search',
                    'status': 'invalid_endpoint'
                }
        else:
            result = {
                'error': f'Method {http_method} not allowed. Only GET is supported.',
                'status': 'method_not_allowed'
            }
        
        # Return response
        if result.get('status') == 'success':
            return {
                'statusCode': 200,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Headers': 'Content-Type',
                    'Access-Control-Allow-Methods': 'GET'
                },
                'body': json.dumps(result['data'])
            }
        elif result.get('status') == 'not_found':
            return {
                'statusCode': 404,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*'
                },
                'body': json.dumps({'error': result['error']})
            }
        elif result.get('status') == 'invalid_endpoint':
            return {
                'statusCode': 404,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*'
                },
                'body': json.dumps({'error': result['error']})
            }
        elif result.get('status') == 'method_not_allowed':
            return {
                'statusCode': 405,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*'
                },
                'body': json.dumps({'error': result['error']})
            }
        else:
            return {
                'statusCode': 500,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*'
                },
                'body': json.dumps({'error': result.get('error', 'Unknown error')})
            }
            
    except Exception as e:
        logger.error(f"Lambda function error: {e}")
        return {
            'statusCode': 500,
            'headers': {
                'Content-Type': 'application/json',
                'Access-Control-Allow-Origin': '*'
            },
            'body': json.dumps({
                'error': f'Internal server error: {str(e)}'
            })
        }


# Keep the main function for local testing
def main():
    """Main function for local testing."""
    # Load configuration from environment variables
    config = {
        's3_bucket': os.environ.get('S3_BUCKET', 'faa-data-bucket-new'),
        's3_transformed_prefix': os.environ.get('S3_TRANSFORMED_PREFIX', 'data/transformed')
    }
    
    # Initialize API handler
    api_handler = FAADataAPI(config)
    
    # Test getting all aircrafts
    print("Testing get_all_aircrafts...")
    result = api_handler.get_all_aircrafts(page=1, page_size=10)
    print(json.dumps(result, indent=2))
    
    # Test search
    print("\nTesting search...")
    search_result = api_handler.search_aircrafts("boeing", ["make", "model"])
    print(json.dumps(search_result, indent=2))


if __name__ == "__main__":
    exit(main())
