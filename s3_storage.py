import boto3
import uuid
from typing import Optional, BinaryIO
from config import Config
from botocore.config import Config as BotoConfig

class S3Storage:
    def __init__(self):
        client_config = {
            'aws_access_key_id': Config.AWS_ACCESS_KEY_ID,
            'aws_secret_access_key': Config.AWS_SECRET_ACCESS_KEY,
            'region_name': Config.AWS_REGION
        }
        
        # Add custom endpoint if configured
        if Config.S3_ENDPOINT_URL:
            client_config['endpoint_url'] = Config.S3_ENDPOINT_URL

        self.s3_client = boto3.client(
            's3',
            **client_config,
            config=BotoConfig(
                signature_version='s3v4',
                s3={'addressing_style': 'path'},
            ),
        )
        self.bucket_name = Config.S3_BUCKET_NAME
        
        # Try to create bucket if it doesn't exist
        try:
            self.s3_client.create_bucket(Bucket=self.bucket_name)
        except Exception as e:
            # Bucket may already exist or creation not allowed
            pass
    
    def upload_file(self, file_data: BinaryIO, file_name: str, content_type: Optional[str] = None) -> str:
        """
        Upload file to S3 and return the S3 key
        """
        # Generate unique filename
        file_extension = file_name.split('.')[-1] if '.' in file_name else ''
        unique_filename = f"{uuid.uuid4()}.{file_extension}" if file_extension else str(uuid.uuid4())
        s3_key = f"memes/{unique_filename}"
        
        # Upload to S3
        extra_args = {}
        if content_type:
            extra_args['ContentType'] = content_type
            
        self.s3_client.upload_fileobj(
            file_data,
            self.bucket_name,
            s3_key,
            ExtraArgs=extra_args
        )
        
        return s3_key
    
    def get_file_url(self, s3_key: str, expiration: int = 3600) -> str:
        """
        Generate presigned URL for file access
        """
        return self.s3_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': self.bucket_name, 'Key': s3_key},
            ExpiresIn=expiration
        )

    def download_file_bytes(self, s3_key: str) -> bytes:
        response = self.s3_client.get_object(Bucket=self.bucket_name, Key=s3_key)
        body = response.get('Body')
        return body.read() if body else b''
    
    def delete_file(self, s3_key: str) -> bool:
        """
        Delete file from S3
        """
        try:
            self.s3_client.delete_object(Bucket=self.bucket_name, Key=s3_key)
            return True
        except Exception as e:
            print(f"Error deleting file from S3: {e}")
            return False
    
    def file_exists(self, s3_key: str) -> bool:
        """
        Check if file exists in S3
        """
        try:
            self.s3_client.head_object(Bucket=self.bucket_name, Key=s3_key)
            return True
        except:
            return False
