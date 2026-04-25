#!/usr/bin/env python3
"""
Database initialization script
"""

from database import Database
from config import Config

def main():
    try:
        Config.validate()
        
        print("Initializing database...")
        db = Database(Config.DATABASE_URL)
        
        print("Creating tables...")
        db.create_tables()
        
        print("Database initialized successfully!")
        
    except Exception as e:
        print(f"Error initializing database: {e}")
        return 1
    
    return 0

if __name__ == "__main__":
    exit(main())
