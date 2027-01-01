set -eu
behive db init
python -c 'import os, psycopg2
with psycopg2.connect(os.environ["BEHIVE_DB_URL"]) as db:
    db.cursor().execute(open("/behive-fixes.sql").read())'
exec behive serve --host 0.0.0.0
