"""Standalone polling worker for a local SQLite development installation."""

import time
from dotenv import load_dotenv

from app.config import Settings
from app.database import database_engine, initialize_database
from app.jobs import pending_ids, process_job


def main():
    load_dotenv()
    settings = Settings.from_env()
    engine = database_engine(settings)
    initialize_database(engine)
    print("Review worker running. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            for job_id in pending_ids(engine):
                print(job_id, process_job(engine, settings, job_id), flush=True)
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
