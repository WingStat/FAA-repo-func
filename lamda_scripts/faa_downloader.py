#!/usr/bin/env python3
import os
import sys
import zipfile
import requests
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any
import hashlib
import time
import json
import boto3
from io import BytesIO

# Configure logging for Lambda (CloudWatch)
logger = logging.getLogger()
logger.setLevel(logging.INFO)

class FAADownloader:
    """Handles downloading and extracting FAA aircraft registration data in Lambda."""
    
    def __init__(self, config: dict):
        """Initialize the FAA downloader with configuration."""
        
        self.config = config
        self.faa_url = config.get('faa_url', "https://registry.faa.gov/database/ReleasableAircraft.zip")
        self.required_files = config.get('required_files', ["MASTER.txt", "ACFTREF.txt", "ENGINE.txt"])
        
        # S3 configuration
        self.s3_bucket = config.get('s3_bucket', os.environ.get('S3_BUCKET', 'faa-registry-data-bucket'))
        self.s3_download_prefix = config.get('s3_download_prefix', 'data/downloads')
        self.s3_extract_prefix = config.get('s3_extract_prefix', 'data/extracted')
        self.s3_archive_prefix = config.get('s3_archive_prefix', 'data/archive')
        
        # Initialize S3 client
        self.s3_client = boto3.client('s3')
        
        # Lambda temp directory
        self.temp_dir = Path('/tmp')
        
        logger.info(f"FAA Downloader initialized for S3 bucket: {self.s3_bucket}")
    
    def _get_file_hash(self, file_path: Path) -> str:
        """Calculate SHA256 hash of a file."""
        hash_sha256 = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_sha256.update(chunk)
        return hash_sha256.hexdigest()
    
    def download_faa_data(self) -> Optional[Path]:
        """Download the FAA aircraft registration data ZIP file."""
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        zip_filename = f"faa_aircraft_data_{timestamp}.zip"
        zip_path = self.temp_dir / zip_filename
        
        logger.info(f"Starting download from: {self.faa_url}")
        logger.info(f"Downloading to temp: {zip_path}")
        
        try:
            # Download with timeout and retry logic
            max_retries = self.config.get('max_retries', 3)
            timeout = self.config.get('download_timeout', 900)
            chunk_size = self.config.get('chunk_size', 8192)
            progress_threshold = self.config.get('progress_threshold', 10)
            
            for attempt in range(max_retries):
                try:
                    response = requests.get(
                        self.faa_url,
                        timeout=timeout,
                        stream=True,
                        headers={
                            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
                        }
                    )
                    response.raise_for_status()
                    
                    # Download file with progress tracking
                    total_size = int(response.headers.get('content-length', 0))
                    downloaded_size = 0
                    
                    with open(zip_path, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=chunk_size):
                            if chunk:
                                f.write(chunk)
                                downloaded_size += len(chunk)
                                
                                # Log progress every N MB (configurable)
                                if downloaded_size % (progress_threshold * 1024 * 1024) == 0:
                                    logger.info(f"Downloaded: {downloaded_size / (1024*1024):.1f} MB")
                    
                    logger.info(f"Download completed successfully: {zip_path}")
                    logger.info(f"File size: {zip_path.stat().st_size / (1024*1024):.2f} MB")
                    
                    # Verify file integrity
                    if self._verify_download(zip_path):
                        return zip_path
                    else:
                        logger.error("Download verification failed")
                        if attempt < max_retries - 1:
                            logger.info(f"Retrying download (attempt {attempt + 2}/{max_retries})")
                            time.sleep(5)
                            continue
                        else:
                            return None
                            
                except requests.exceptions.RequestException as e:
                    logger.error(f"Download attempt {attempt + 1} failed: {e}")

                    if attempt < max_retries - 1:
                        logger.info(f"Retrying download (attempt {attempt + 2}/{max_retries})")
                        time.sleep(self.config.get('retry_delay', 10))
                    else:
                        logger.error("All download attempts failed")
                        return None
                        
        except Exception as e:
            logger.error(f"Unexpected error during download: {e}")
            return None
    
    def _verify_download(self, zip_path: Path) -> bool:
        """Verify that the downloaded file is a valid ZIP file."""
        try:
            with zipfile.ZipFile(zip_path, 'r') as zip_file:
                # Check if it's a valid ZIP file
                zip_file.testzip()
                
                # Check if it contains our required files
                file_list = zip_file.namelist()
                logger.info(f"ZIP contains {len(file_list)} files")
                
                # Log first few files for debugging
                for i, filename in enumerate(file_list[:10]):
                    logger.info(f"  {i+1}: {filename}")
                
                if len(file_list) > 10:
                    logger.info(f"  ... and {len(file_list) - 10} more files")
                
                return True
                
        except zipfile.BadZipFile:
            logger.error("Downloaded file is not a valid ZIP file")
            return False
        except Exception as e:
            logger.error(f"Error verifying ZIP file: {e}")
            return False
    
    def extract_and_upload_to_s3(self, zip_path: Path) -> Dict[str, Any]:
        """Extract required files and upload to S3."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        extract_path = self.temp_dir / f"faa_extract_{timestamp}"
        extract_path.mkdir(exist_ok=True)
        
        logger.info(f"Extracting required files to temp: {extract_path}")
        
        try:
            with zipfile.ZipFile(zip_path, 'r') as zip_file:
                extracted_files = []
                s3_upload_results = []
                
                for filename in zip_file.namelist():
                    # Look for our required files (case-insensitive)
                    if any(req_file.lower() in filename.lower() for req_file in self.required_files):
                        # Extract the file
                        zip_file.extract(filename, extract_path)
                        extracted_files.append(filename)
                        logger.info(f"Extracted: {filename}")
                        
                        # Upload to S3
                        file_path = extract_path / filename
                        s3_key = f"{self.s3_extract_prefix}/faa_extract_{timestamp}/{filename}"
                        
                        try:
                            self.s3_client.upload_file(
                                str(file_path), 
                                self.s3_bucket, 
                                s3_key
                            )
                            s3_upload_results.append({
                                'filename': filename,
                                's3_key': s3_key,
                                'status': 'success'
                            })
                            logger.info(f"Uploaded to S3: {s3_key}")
                        except Exception as e:
                            logger.error(f"Failed to upload {filename} to S3: {e}")
                            s3_upload_results.append({
                                'filename': filename,
                                's3_key': s3_key,
                                'status': 'failed',
                                'error': str(e)
                            })
                
                # Upload ZIP file to S3 downloads folder
                s3_download_key = f"{self.s3_download_prefix}/faa_aircraft_data_{timestamp}.zip"
                try:
                    self.s3_client.upload_file(
                        str(zip_path), 
                        self.s3_bucket, 
                        s3_download_key
                    )
                    logger.info(f"Uploaded ZIP to S3: {s3_download_key}")
                except Exception as e:
                    logger.error(f"Failed to upload ZIP to S3: {e}")
                
                # Verify we got all required files
                if len(extracted_files) >= len(self.required_files):
                    logger.info(f"Successfully extracted {len(extracted_files)} required files")
                    
                    # Create metadata file
                    metadata = {
                        'timestamp': timestamp,
                        'extracted_files': extracted_files,
                        's3_download_key': s3_download_key,
                        's3_extract_prefix': f"{self.s3_extract_prefix}/faa_extract_{timestamp}",
                        'upload_results': s3_upload_results,
                        'status': 'success'
                    }
                    
                    # Upload metadata to S3
                    metadata_key = f"{self.s3_extract_prefix}/faa_extract_{timestamp}/metadata.json"
                    try:
                        self.s3_client.put_object(
                            Bucket=self.s3_bucket,
                            Key=metadata_key,
                            Body=json.dumps(metadata, indent=2),
                            ContentType='application/json'
                        )
                        logger.info(f"Uploaded metadata to S3: {metadata_key}")
                    except Exception as e:
                        logger.error(f"Failed to upload metadata: {e}")
                    
                    return metadata
                else:
                    logger.error(f"Missing required files. Expected: {self.required_files}")
                    logger.error(f"Found: {extracted_files}")
                    return {
                        'status': 'failed',
                        'error': f"Missing required files. Expected: {self.required_files}, Found: {extracted_files}"
                    }
                    
        except Exception as e:
            logger.error(f"Error during extraction: {e}")
            return {
                'status': 'failed',
                'error': str(e)
            }
    
    def cleanup_temp_files(self):
        """Clean up temporary files in Lambda /tmp directory."""
        try:
            import shutil
            # Clean up temp directory
            for item in self.temp_dir.iterdir():
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            logger.info("Cleaned up temporary files")
        except Exception as e:
            logger.warning(f"Could not clean up all temp files: {e}")
    
    def run(self) -> Dict[str, Any]:
        """Main execution method for the FAA downloader."""
        logger.info("Starting FAA data download process in Lambda")
        
        try:
            # Step 1: Download the ZIP file
            zip_path = self.download_faa_data()
            if not zip_path:
                logger.error("Failed to download FAA data")
                return {
                    'status': 'failed',
                    'error': 'Download failed'
                }
            
            # Step 2: Extract and upload to S3
            result = self.extract_and_upload_to_s3(zip_path)
            
            # Step 3: Cleanup temp files
            self.cleanup_temp_files()
            
            if result.get('status') == 'success':
                logger.info("FAA data download process completed successfully")
                return result
            else:
                logger.error("Failed to extract and upload files")
                return result
            
        except Exception as e:
            logger.error(f"Unexpected error in main process: {e}")
            return {
                'status': 'failed',
                'error': str(e)
            }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Lambda handler function for FAA data download."""
    logger.info("Lambda function triggered")
    logger.info(f"Event: {json.dumps(event)}")
    
    try:
        # Load configuration from environment variables
        config = {
            'faa_url': os.environ.get('FAA_URL', 'https://registry.faa.gov/database/ReleasableAircraft.zip'),
            's3_bucket': os.environ.get('S3_BUCKET'),
            's3_download_prefix': os.environ.get('S3_DOWNLOAD_PREFIX', 'data/downloads'),
            's3_extract_prefix': os.environ.get('S3_EXTRACT_PREFIX', 'data/extracted'),
            'max_retries': int(os.environ.get('MAX_RETRIES', '3')),
            'download_timeout': int(os.environ.get('DOWNLOAD_TIMEOUT', '900')),
            'chunk_size': int(os.environ.get('CHUNK_SIZE', '8192')),
            'progress_threshold': int(os.environ.get('PROGRESS_THRESHOLD', '10')),
            'retry_delay': int(os.environ.get('RETRY_DELAY', '10'))
        }
        
        # Validate required configuration
        if not config['s3_bucket']:
            return {
                'statusCode': 400,
                'body': json.dumps({
                    'error': 'S3_BUCKET environment variable is required'
                })
            }
        
        # Initialize and run the downloader
        downloader = FAADownloader(config)
        result = downloader.run()
        
        if result.get('status') == 'success':
            return {
                'statusCode': 200,
                'body': json.dumps({
                    'message': 'FAA data download completed successfully',
                    'result': result
                })
            }
        else:
            return {
                'statusCode': 500,
                'body': json.dumps({
                    'error': 'FAA data download failed',
                    'result': result
                })
            }
            
    except Exception as e:
        logger.error(f"Lambda function error: {e}")
        return {
            'statusCode': 500,
            'body': json.dumps({
                'error': f'Lambda function error: {str(e)}'
            })
        }


# Keep the main function for local testing
def main():
    """Main function for local testing."""
    # Load configuration from environment variables
    config = {
        'faa_url': os.environ.get('FAA_URL', 'https://registry.faa.gov/database/ReleasableAircraft.zip'),
        's3_bucket': os.environ.get('S3_BUCKET', 'your-faa-bucket'),
        's3_download_prefix': os.environ.get('S3_DOWNLOAD_PREFIX', 'data/downloads'),
        's3_extract_prefix': os.environ.get('S3_EXTRACT_PREFIX', 'data/extracted'),
        'max_retries': int(os.environ.get('MAX_RETRIES', '3')),
        'download_timeout': int(os.environ.get('DOWNLOAD_TIMEOUT', '900')),
        'chunk_size': int(os.environ.get('CHUNK_SIZE', '8192')),
        'progress_threshold': int(os.environ.get('PROGRESS_THRESHOLD', '10')),
        'retry_delay': int(os.environ.get('RETRY_DELAY', '10'))
    }
    
    # Initialize and run the downloader
    downloader = FAADownloader(config)
    result = downloader.run()
    
    if result.get('status') == 'success':
        logger.info("Process completed successfully")
        print(json.dumps(result, indent=2))
        exit(0)
    else:
        logger.error("Process failed")
        print(json.dumps(result, indent=2))
        exit(1)


if __name__ == "__main__":
    main() 