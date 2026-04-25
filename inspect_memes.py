#!/usr/bin/env python3

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import Database, Meme
from config import Config

def inspect_memes():
    Config.validate()
    db = Database(Config.DATABASE_URL)
    session = db.get_session()

    try:
        memes = session.query(Meme).all()
        print(f"Total memes in database: {len(memes)}")

        for meme in memes:
            print(f"ID: {meme.id}, S3 Key: {meme.s3_key}, File Name: {meme.file_name}, Type: {meme.file_type}")

    except Exception as e:
        print(f"Error: {e}")
    finally:
        session.close()

if __name__ == '__main__':
    inspect_memes()
