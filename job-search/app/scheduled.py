"""Run the project's daily search on the server using the same register as the website."""
import sys
import time

import api


def main():
    api.check_live_workspace()
    day = api.today()
    archived = api.archive_old_jobs(day)
    print(f'Archived {archived} jobs older than six weeks.', flush=True)
    deadline = time.monotonic() + 1800
    while True:
        try:
            ident, launch = api.claim_search(day)
            break
        except api.Problem as error:
            if error.status != 409 or time.monotonic() >= deadline:
                raise
            time.sleep(15)
    if launch:
        api.search_worker(ident)
    with api.connect() as db:
        row = db.execute('SELECT status, message, error FROM search_runs WHERE id=?', (ident,)).fetchone()
    print(row['error'] or row['message'], flush=True)
    return 0 if row['status'] == 'complete' else 1


if __name__ == '__main__':
    sys.exit(main())
