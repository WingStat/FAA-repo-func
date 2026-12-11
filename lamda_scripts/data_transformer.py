#!/usr/bin/env python3
import csv
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
import re
import sys
import os
import json
import boto3
from io import StringIO, BytesIO

# Configure logging for Lambda (CloudWatch)
logger = logging.getLogger()
logger.setLevel(logging.INFO)

class FAADataTransformer:
    """Transforms FAA text files into cleaned, structured data in Lambda."""
    
    def __init__(self, config: dict):
        """
        Initialize the data transformer.
        
        Args:
            config: Configuration dictionary
        """
        self.config = config
        
        # S3 configuration
        self.s3_bucket = config.get('s3_bucket', os.environ.get('S3_BUCKET', 'faa-registry-data-bucket'))
        self.s3_extract_prefix = config.get('s3_extract_prefix', 'data/extracted')
        self.s3_transformed_prefix = config.get('s3_transformed_prefix', 'data/transformed')
        
        # Initialize S3 client
        self.s3_client = boto3.client('s3')
        
        # Lambda temp directory
        self.temp_dir = Path('/tmp')
        
        # Field mappings for the three files (based on actual FAA file structure)
        self.master_fields = [
            'n_number', 'serial_number', 'mfr_mdl_code', 'eng_mfr_mdl', 'year_mfr',
            'type_registrant', 'name', 'street', 'street2', 'city', 'state', 'zip_code',
            'region', 'county', 'country', 'last_action_date', 'cert_issue_date',
            'certification', 'type_aircraft', 'type_engine', 'status_code', 'mode_s_code',
            'fract_owner', 'air_worth_date', 'other_names_1', 'other_names_2',
            'other_names_3', 'other_names_4', 'other_names_5', 'expiration_date',
            'unique_id', 'kit_mfr', 'kit_model', 'mode_s_code_hex'
        ]
        
        self.acftref_fields = [
            'code', 'mfr', 'model', 'type_acft', 'type_eng', 'ac_cat', 'build_cert_ind',
            'no_eng', 'no_seats', 'ac_weight', 'speed', 'tc_data_sheet', 'tc_data_holder'
        ]
        
        self.engine_fields = [
            'code', 'mfr', 'model', 'type', 'horsepower', 'thrust'
        ]
        
        # Required output fields (exactly matching user specifications)
        self.output_fields = [
            'n_number', 'serial_number', 'year_of_manufacture', 'make', 'model', 'engine_model',
            'type_of_registrant', 'name', 'street', 'city', 'state', 'zip_code', 'region', 
            'county', 'country', 'certification_issue_date', 'type_of_aircraft', 'type_of_engine',
            'status_code', 'mode_s_code', 'fractional_ownership_flag', 'airworthiness_date',
            'alternate_names', 'expiration_date', 'unique_id'
        ]
    
        logger.info(f"FAA Data Transformer initialized for S3 bucket: {self.s3_bucket}")
    
    def download_from_s3(self, s3_key: str) -> str:
        """Download file content from S3."""
        try:
            # If the s3_key is a directory pattern, find the latest extraction
            if s3_key.endswith('/'):
                # Find the latest extraction directory
                latest_extract_dir = self._find_latest_extract_directory()
                if not latest_extract_dir:
                    raise Exception(f"No extraction directory found in {s3_key}")
                s3_key = latest_extract_dir
            
            response = self.s3_client.get_object(Bucket=self.s3_bucket, Key=s3_key)
            content = response['Body'].read().decode('utf-8', errors='ignore')
            logger.info(f"Downloaded {s3_key} from S3")
            return content
        except Exception as e:
            logger.error(f"Error downloading {s3_key} from S3: {e}")
            raise
    
    def _find_latest_extract_directory(self) -> str:
        """Find the latest extraction directory in S3."""
        try:
            logger.info(f"Searching for extraction directories in prefix: {self.s3_extract_prefix}")
            
            # First try with delimiter to find "directories"
            response = self.s3_client.list_objects_v2(
                Bucket=self.s3_bucket,
                Prefix=self.s3_extract_prefix,
                Delimiter='/'
            )
            
            logger.info(f"S3 response with delimiter: {response}")
            
            # Check for CommonPrefixes (directories)
            if 'CommonPrefixes' in response and response['CommonPrefixes']:
                extract_dirs = []
                for prefix_info in response['CommonPrefixes']:
                    prefix = prefix_info['Prefix']
                    if 'faa_extract_' in prefix:
                        extract_dirs.append(prefix)
                        logger.info(f"Found extraction directory: {prefix}")
                
                if extract_dirs:
                    # Sort by name (newest first since timestamp format is sortable)
                    extract_dirs.sort(reverse=True)
                    latest_dir = extract_dirs[0]
                    logger.info(f"Using latest extraction directory: {latest_dir}")
                    return latest_dir
            
            # If CommonPrefixes didn't work, try without delimiter to see all objects
            logger.info("CommonPrefixes not found, trying without delimiter...")
            # Read every page: one call stops at 1,000 keys, before the newest extractions.
            paginator = self.s3_client.get_paginator('list_objects_v2')
            objects = [
                obj
                for page in paginator.paginate(Bucket=self.s3_bucket, Prefix=self.s3_extract_prefix)
                for obj in page.get('Contents', [])
            ]
            
            # Look for directory-like prefixes (ending with /)
            extract_dirs = []
            for obj in objects:
                key = obj['Key']
                logger.info(f"Found object: {key}")
                
                # Check if this looks like a directory (ends with / or contains faa_extract_)
                if 'faa_extract_' in key:
                    # If it ends with /, it's a directory
                    if key.endswith('/'):
                        extract_dirs.append(key)
                        logger.info(f"Found extraction directory: {key}")
                    # If it doesn't end with /, check if it's a file in a faa_extract directory
                    elif '/' in key:
                        # Extract the directory part
                        dir_part = key.rsplit('/', 1)[0] + '/'
                        if 'faa_extract_' in dir_part and dir_part not in extract_dirs:
                            extract_dirs.append(dir_part)
                            logger.info(f"Found extraction directory from file: {dir_part}")
            
            if extract_dirs:
                # Sort by name (newest first since timestamp format is sortable)
                extract_dirs.sort(reverse=True)
                latest_dir = extract_dirs[0]
                logger.info(f"Using latest extraction directory: {latest_dir}")
                return latest_dir
            
            # If still no directories found, raise exception
            raise Exception(f"No faa_extract directories found in {self.s3_extract_prefix}")
            
        except Exception as e:
            logger.error(f"Error finding latest extraction directory: {e}")
            raise
    
    def parse_master_file(self, file_content: str) -> List[Dict]:
        """Parse MASTER.txt file content and extract aircraft registration data."""
        logger.info("Parsing MASTER file content")
        
        records = []
        try:
            # Create StringIO object from content
            csv_content = StringIO(file_content)
            csv_reader = csv.reader(csv_content)
            
            # Skip header row
            next(csv_reader)
            
            for line_num, row in enumerate(csv_reader, 2):
                if not row or len(row) < 30:  # Ensure minimum columns
                    continue
                
                # Parse CSV row
                record = self._parse_master_row(row)
                if record:
                    records.append(record)
                
                # Log progress every 10000 records
                if line_num % 10000 == 0:
                    logger.info(f"Processed {line_num} lines from MASTER file")
            
            logger.info(f"Successfully parsed {len(records)} records from MASTER file")
            return records
            
        except Exception as e:
            logger.error(f"Error parsing MASTER file: {e}")
            return []
    
    def _parse_master_row(self, row: List[str]) -> Optional[Dict]:
        """Parse a single CSV row from MASTER.txt."""
        try:
            # Map CSV columns to field names
            record = {}
            for i, field in enumerate(self.master_fields):
                if i < len(row):
                    record[field] = row[i].strip()
                else:
                    record[field] = ''
            
            return record
            
        except Exception as e:
            logger.error(f"Error parsing master row: {e}")
            return None
    
    def parse_acftref_file(self, file_content: str) -> List[Dict]:
        """Parse ACFTREF.txt file content."""
        logger.info("Parsing ACFTREF file content")
        
        records = []
        try:
            csv_content = StringIO(file_content)
            csv_reader = csv.reader(csv_content)
            
            # Skip header row
            next(csv_reader)
            
            for line_num, row in enumerate(csv_reader, 2):
                if not row or len(row) < 12:
                    continue
                
                record = {}
                for i, field in enumerate(self.acftref_fields):
                    if i < len(row):
                        record[field] = row[i].strip()
                    else:
                        record[field] = ''
                
                records.append(record)
            
            logger.info(f"Successfully parsed {len(records)} records from ACFTREF file")
            return records
            
        except Exception as e:
            logger.error(f"Error parsing ACFTREF file: {e}")
            return []
    
    def parse_engine_file(self, file_content: str) -> List[Dict]:
        """Parse ENGINE.txt file content."""
        logger.info("Parsing ENGINE file content")
        
        records = []
        try:
            csv_content = StringIO(file_content)
            csv_reader = csv.reader(csv_content)
            
            # Skip header row
            next(csv_reader)
            
            for line_num, row in enumerate(csv_reader, 2):
                if not row or len(row) < 5:
                    continue
                
                record = {}
                for i, field in enumerate(self.engine_fields):
                    if i < len(row):
                        record[field] = row[i].strip()
                    else:
                        record[field] = ''
                
                records.append(record)
            
            logger.info(f"Successfully parsed {len(records)} records from ENGINE file")
            return records
            
        except Exception as e:
            logger.error(f"Error parsing ENGINE file: {e}")
            return []
    
    def merge_records(self, master_records: List[Dict], acftref_records: List[Dict], 
                     engine_records: List[Dict]) -> List[Dict]:
        """Merge records from all three files based on N-number and model codes."""
        logger.info("Merging records from all files...")
        
        # Create lookup dictionaries
        master_lookup = {r['n_number']: r for r in master_records if r.get('n_number')}
        acftref_lookup = {r['code']: r for r in acftref_records if r.get('code')}
        engine_lookup = {r['code']: r for r in engine_records if r.get('code')}
        
        merged_records = []
        
        # Process all N-numbers from master file
        for n_number, master_record in master_lookup.items():
            # Get related records from other files
            mfr_mdl_code = master_record.get('mfr_mdl_code', '')
            eng_mfr_mdl = master_record.get('eng_mfr_mdl', '')
            
            acftref_record = acftref_lookup.get(mfr_mdl_code, {})
            engine_record = engine_lookup.get(eng_mfr_mdl, {})
            
            # Merge into single record
            merged_record = self._merge_single_record(n_number, master_record, acftref_record, engine_record)
            
            if merged_record:
                merged_records.append(merged_record)
        
        logger.info(f"Successfully merged {len(merged_records)} records")
        return merged_records
    
    def _merge_single_record(self, n_number: str, master_record: Dict, 
                           acftref_record: Dict, engine_record: Dict) -> Optional[Dict]:
        """Merge a single aircraft record from all three sources."""
        try:
            # Create the final merged record
            merged = {}
            
            # Map fields from master record
            merged['n_number'] = master_record.get('n_number', '')
            merged['serial_number'] = master_record.get('serial_number', '')
            merged['year_of_manufacture'] = master_record.get('year_mfr', '')
            merged['type_of_registrant'] = master_record.get('type_registrant', '')
            merged['name'] = master_record.get('name', '')
            merged['street'] = master_record.get('street', '')
            merged['city'] = master_record.get('city', '')
            merged['state'] = master_record.get('state', '')
            merged['zip_code'] = master_record.get('zip_code', '')
            merged['region'] = master_record.get('region', '')
            merged['county'] = master_record.get('county', '')
            merged['country'] = master_record.get('country', '')
            merged['certification_issue_date'] = master_record.get('cert_issue_date', '')
            merged['type_of_aircraft'] = master_record.get('type_aircraft', '')
            merged['type_of_engine'] = master_record.get('type_engine', '')
            merged['status_code'] = master_record.get('status_code', '')
            merged['mode_s_code'] = master_record.get('mode_s_code', '')
            merged['fractional_ownership_flag'] = master_record.get('fract_owner', '')
            merged['airworthiness_date'] = master_record.get('air_worth_date', '')
            merged['expiration_date'] = master_record.get('expiration_date', '')
            
            # Get make and model from ACFTREF data, fallback to parsed master code.
            if acftref_record:
                merged['make'] = acftref_record.get('mfr', '')
                merged['model'] = acftref_record.get('model', '')
            else:
                raw_model = master_record.get('mfr_mdl_code', '').split()
                merged['make'] = raw_model[0] if raw_model else ''
                merged['model'] = ' '.join(raw_model[1:]) if len(raw_model) > 1 else ''
            
            # Get engine model from ENGINE data
            if engine_record:
                merged['engine_model'] = engine_record.get('model', '')
            else:
                merged['engine_model'] = ''

            merged['alternate_names'] = '; '.join(filter(None, [
                master_record.get('other_names_1', ''),
                master_record.get('other_names_2', ''),
                master_record.get('other_names_3', ''),
                master_record.get('other_names_4', ''),
                master_record.get('other_names_5', '')
            ]))
            
            # Generate unique_id
            if master_record.get('unique_id', '').strip():
                merged['unique_id'] = master_record.get('unique_id', '').strip()
            else:
                serial_number = merged.get('serial_number', '')
                if serial_number:
                    merged['unique_id'] = f"{n_number}{serial_number}"
                else:
                    merged['unique_id'] = n_number
            
            return merged
            
        except Exception as e:
            logger.warning(f"Error merging record for N-number {n_number}: {e}")
            return None
    
    def save_to_csv(self, records: List[Dict], filename: str = None) -> Path:
        """Save merged records to CSV file."""
        if not filename:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"faa_registry_cleaned_{timestamp}.csv"
        
        output_path = self.temp_dir / filename
        
        logger.info(f"Saving {len(records)} records to {output_path}")
        
        try:
            with open(output_path, 'w', newline='', encoding='utf-8') as csvfile:
                writer = csv.DictWriter(csvfile, fieldnames=self.output_fields)
                writer.writeheader()
                
                for record in records:
                    # Ensure all fields are present
                    row = {field: record.get(field, '') for field in self.output_fields}
                    writer.writerow(row)
            
            logger.info(f"Successfully saved {len(records)} records to {output_path}")
            return output_path
            
        except Exception as e:
            logger.error(f"Error saving CSV file: {e}")
            raise
    
    def upload_to_s3(self, file_path: Path, s3_key: str) -> bool:
        """Upload file to S3."""
        try:
            with open(file_path, 'rb') as f:
                self.s3_client.put_object(
                    Bucket=self.s3_bucket,
                    Key=s3_key,
                    Body=f
                )
            logger.info(f"Uploaded {file_path} to S3: {s3_key}")
            return True
        except Exception as e:
            logger.error(f"Error uploading to S3: {e}")
            return False
    
    def transform_data(self, extract_path: str = None) -> Tuple[Path, int]:
        """
        Transform FAA data from extracted files to cleaned CSV.
        
        Args:
            extract_path: Optional path to extracted files (not used in Lambda)
            
        Returns:
            Tuple of (output_csv_path, record_count)
        """
        logger.info("Starting data transformation from S3")
        
        try:
            # Download files from S3 - find the latest extraction directory first
            latest_extract_dir = self._find_latest_extract_directory()
            master_content = self.download_from_s3(f"{latest_extract_dir}MASTER.txt")
            acftref_content = self.download_from_s3(f"{latest_extract_dir}ACFTREF.txt")
            engine_content = self.download_from_s3(f"{latest_extract_dir}ENGINE.txt")
            
            # Parse all three files
            master_records = self.parse_master_file(master_content)
            acftref_records = self.parse_acftref_file(acftref_content)
            engine_records = self.parse_engine_file(engine_content)
            
            # Merge records
            merged_records = self.merge_records(master_records, acftref_records, engine_records)
            
            # Save to CSV
            output_path = self.save_to_csv(merged_records)
            
            # Upload to S3
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            s3_key = f"{self.s3_transformed_prefix}/faa_registry_cleaned_{timestamp}.csv"
            
            if self.upload_to_s3(output_path, s3_key):
                logger.info(f"Data transformation completed. {len(merged_records)} records saved to S3: {s3_key}")
                return output_path, len(merged_records)
            else:
                raise Exception("Failed to upload transformed data to S3")
                
        except Exception as e:
            logger.error(f"Data transformation failed: {e}")
            raise

def lambda_handler(event, context):
    """
    AWS Lambda handler function for FAA data transformation.
    
    Expected event structure:
    {
        "config": {
            "s3_bucket": "your-s3-bucket-name",
            "s3_extract_prefix": "data/extracted",
            "s3_transformed_prefix": "data/transformed"
        }
    }
    """
    try:
        # Get configuration from event or environment
        event = event or {}
        config = event.get('config', {})
        
        # Initialize transformer
        transformer = FAADataTransformer(config)
        
        # Transform data
        output_path, record_count = transformer.transform_data()
        
        return {
            'statusCode': 200,
            'body': json.dumps({
                'message': 'Data transformation completed successfully',
                'record_count': record_count,
                'output_path': str(output_path)
            })
        }
        
    except Exception as e:
        logger.error(f"Lambda handler error: {e}")
        return {
            'statusCode': 500,
            'body': json.dumps({
                'error': 'Data transformation failed',
                'message': str(e)
            })
        } 