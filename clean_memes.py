#!/usr/bin/env python3

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import Database, Meme
from s3_storage import S3Storage
from config import Config

def clean_missing_memes():
    Config.validate()
    db = Database(Config.DATABASE_URL)
    s3 = S3Storage()
    session = db.get_session()

    try:
        memes = session.query(Meme).all()
        print(f"Checking {len(memes)} memes...")

        to_delete = []
        for meme in memes:
            if not s3.file_exists(meme.s3_key):
                print(f"Deleting meme ID {meme.id} with missing S3 file: {meme.s3_key}")
                to_delete.append(meme)

        for meme in to_delete:
            session.delete(meme)

        session.commit()
        print(f"Deleted {len(to_delete)} memes with missing files")

    except Exception as e:
        print(f"Error: {e}")
        session.rollback()
    finally:
        session.close()

if __name__ == '__main__':
    clean_missing_memes()
