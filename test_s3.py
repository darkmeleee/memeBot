#!/usr/bin/env python3

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from s3_storage import S3Storage
from config import Config

def test_s3():
    Config.validate()
    s3 = S3Storage()

    print(f"Bucket: {s3.bucket_name}")
    print(f"Endpoint: {Config.S3_ENDPOINT_URL}")

    # Test file existence for the keys from database
    keys = [
        "memes/b703cc5c-ed3c-498d-bc02-eb7473a765fe.jpg",
        "memes/4aeb52b8-411f-4940-b477-bdea3cc41914.jpg",
        "memes/c341345a-9cbb-4bbd-b736-75eb1dc12696.jpg"
    ]

    for key in keys:
        exists = s3.file_exists(key)
        print(f"File {key} exists: {exists}")

    # Try to generate a presigned URL for one
    try:
        url = s3.get_file_url(keys[0], expiration=60)
        print(f"Presigned URL: {url}")
    except Exception as e:
        print(f"Error generating URL: {e}")

if __name__ == '__main__':
    test_s3()
