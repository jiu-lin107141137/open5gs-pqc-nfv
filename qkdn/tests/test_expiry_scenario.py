import sqlite3

from distributed_qkdn.tools.expiry_check import check


def test_all_expiry_cases_and_monotonic_lifecycle(tmp_path):
    now = [100.]
    def wait(seconds): now[0] += seconds
    report = check(tmp_path, clock=lambda: now[0], wait=wait)
    assert report['status'] == 'passed' and len(report['checks']) == 5
    assert now[0] >= 106
    db = sqlite3.connect(tmp_path/'expiry.sqlite3')
    try:
        events = [r[0] for r in db.execute("SELECT state FROM events WHERE id='reservation' ORDER BY seq")]
        assert events == ['candidate', 'prepared', 'available', 'reserved', 'uncertain', 'expired']
        assert db.execute('SELECT COUNT(*) FROM keys WHERE material IS NOT NULL').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM grants WHERE material IS NOT NULL').fetchone()[0] == 0
        assert dict(db.execute('SELECT id,state FROM grants')) == {
            'expired-grant': 'expired', 'fresh-grant': 'delivered'}
    finally:
        db.close()
