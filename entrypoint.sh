#!/usr/bin/env sh
set -e

python3 -c "from config import Config; Config.validate(); from database import Database; Database(Config.DATABASE_URL).create_tables(); print('DB ready')"

exec "$@"
