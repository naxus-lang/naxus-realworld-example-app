"""Coordinate blocked commits using only dedicated test-cluster sessions."""
from contextlib import contextmanager
import subprocess
import time

ARTICLE = 'realworld."Article"'
TICKET = 'realworld."IdempotencyRecord"'
WRITERS = " FROM pg_stat_activity WHERE application_name='rw_writer' AND wait_event_type='Lock'"


def eventually(test):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        result = test()
        if result:
            return result
        time.sleep(.02)
    raise AssertionError("waiting for database observation")


@contextmanager
def hold(db):
    with subprocess.Popen(["psql","-XqAt","-v","ON_ERROR_STOP=1","-d",db.db], env=db.env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as gate:
        gate.stdin.write("SELECT pg_advisory_lock(73148); SELECT 'locked';\n")
        gate.stdin.flush()
        assert gate.stdout.readline().strip()=='' and gate.stdout.readline().strip()=='locked'
        try:
            yield
        finally:
            gate.stdin.close()
            gate.wait(timeout=4)


PAUSE = f'''CREATE FUNCTION realworld.pause_result() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN PERFORM pg_advisory_xact_lock(73148); RETURN NEW; END $$;
    CREATE TRIGGER pause_result AFTER UPDATE OF "responseVersion" ON {TICKET}
    FOR EACH ROW EXECUTE FUNCTION realworld.pause_result()'''
RESUME = f'DROP TRIGGER pause_result ON {TICKET}; DROP FUNCTION realworld.pause_result()'
