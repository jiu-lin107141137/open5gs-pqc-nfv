import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from latency import core  # noqa: E402

UE1 = 'imsi-001011234567891'
TO = dict(core.DEFAULT_TIMEOUTS)


def L(ts, msg, level='debug', logger='nas', ue=None):
    """Build a docker -t line; ts = seconds after 2026-11-18 00:00:00.000."""
    base = core.parse_uets('2026-11-18 00:00:00.000')
    import datetime as dt
    t = dt.datetime.fromtimestamp(base + ts, dt.timezone.utc)
    uets = t.strftime('%Y-%m-%d %H:%M:%S.') + f'{t.microsecond // 1000:03d}'
    dts = t.strftime('%Y-%m-%dT%H:%M:%S.%f') + '000Z'
    lg = f'{ue.removeprefix("imsi-")}|{logger}' if ue else logger
    return f'{dts} [{uets}] [{lg}] [{level}] {msg}'


BASE = core.parse_uets('2026-11-18 00:00:00.000')


def feed(tr, lines, ue=UE1):
    for ln in lines:
        ev = core.parse_line(ln, ue)
        if ev:
            tr.feed(ev)


class ParseTests(unittest.TestCase):
    def test_single_and_prefixed(self):
        e = core.parse_line(L(1.234, 'Sending Initial Registration'), UE1)
        self.assertEqual((e.ue, e.kind), (UE1, 'REQ'))
        self.assertAlmostEqual(e.t - BASE, 1.234, places=3)
        e2 = core.parse_line(L(2, 'Registration accept received',
                               ue='imsi-001011234567900'), UE1)
        self.assertEqual(e2.ue, 'imsi-001011234567900')
        self.assertEqual(e2.kind, 'ACCEPT')

    def test_timer_and_unknown(self):
        e = core.parse_line(L(1, 'NAS timer[3511] expired [1]'), UE1)
        self.assertEqual((e.kind, e.data['code']), ('TIMER', '3511'))
        self.assertIsNone(core.parse_line(L(1, 'UE switches to state [X]', 'info'), UE1))
        e = core.parse_line(L(1, 'something bad', 'error'), UE1)
        self.assertEqual(e.kind, 'ERROR')
        self.assertIsNone(core.parse_line('garbage', UE1))

    def test_imsi_list_keeps_zeros(self):
        l = core.imsi_list('imsi-001011234567891', 100)
        self.assertEqual(l[0], 'imsi-001011234567891')
        self.assertEqual(l[9], 'imsi-001011234567900')
        self.assertEqual(l[-1], 'imsi-001011234567990')
        self.assertTrue(all(len(x) == 20 for x in l))
        self.assertEqual(core.imsi_list('001019999999999', 2)[1], 'imsi-001020000000000')


class FlowTests(unittest.TestCase):
    def rereg(self, tr, t):
        return tr.open_flow('rereg', 1, BASE + t, BASE + t)

    def test_normal_rereg_with_gate(self):
        tr = core.UeTracker(UE1, TO)
        tr.ready = True
        f = self.rereg(tr, 10)
        self.assertFalse(tr.ready)
        feed(tr, [L(10.001, 'Starting de-registration procedure due to [x]'),
                  L(10.130, '[REREG-GATE] Waiting for old RRC release'),
                  L(10.130, 'De-registration is successful', 'info'),
                  L(10.131, '[REREG-GATE] Old RRC release handled; re-registration unblocked'),
                  L(10.131, 'Sending Initial Registration'),
                  L(10.351, 'Registration accept received'),
                  L(10.351, 'Initial Registration is successful', 'info'),
                  L(10.570, 'PDU Session establishment is successful PSI[1]', 'info'),
                  L(10.600, 'Connection setup for PDU session[1] is successful, '
                            'TUN interface[uesimtun0, 10.45.0.9] is up.', 'info')])
        self.assertEqual(f.result, 'success')
        self.assertAlmostEqual(f.latency_ms, 220.0, places=0)
        self.assertEqual((f.gate_wait is not None, f.gate_release is not None), (True, True))
        self.assertEqual(f.tun_ip, '10.45.0.9')   # TUN line follows PDU success
        self.assertTrue(tr.ready)

    def test_accept_ignored_then_t3511_retry_latency_from_first_attempt(self):
        tr = core.UeTracker(UE1, TO)
        f = self.rereg(tr, 0)
        feed(tr, [L(0.1, 'De-registration is successful', 'info'),
                  L(0.1, 'Sending Initial Registration'),
                  L(0.3, 'Registration Accept ignored since the MM state is not X', 'warning'),
                  L(10.3, 'NAS timer[3511] expired [1]'),
                  L(10.3, 'Initial registration required due to [T3511-EXPIRY-IN-ATT-REG]'),
                  L(10.3, 'Sending Initial Registration'),
                  L(10.32, 'Registration accept received'),
                  L(10.32, 'Initial Registration is successful', 'info'),
                  L(10.5, 'PDU Session establishment is successful PSI[1]', 'info')])
        self.assertEqual(f.result, 'success')
        self.assertEqual(len(f.attempts), 2)
        self.assertEqual(f.attempts[1][1], 'T3511-EXPIRY-IN-ATT-REG')
        self.assertEqual(f.accept_ignored, 1)
        self.assertAlmostEqual(f.latency_ms, 10220.0, places=0)   # not 20 ms
        self.assertEqual(f.timers[0][2], 'retry:t3511-reattempt')

    def test_registration_timeout_no_zero_latency_and_late_recovery(self):
        tr = core.UeTracker(UE1, TO)
        f = self.rereg(tr, 0)
        feed(tr, [L(0.1, 'De-registration is successful', 'info'),
                  L(0.1, 'Sending Initial Registration')])
        tr.check_deadlines(BASE + 0.1 + TO['registration_s'] - 0.01)
        self.assertEqual(f.result, 'in_progress')
        tr.check_deadlines(BASE + 0.1 + TO['registration_s'] + 0.01)
        self.assertEqual((f.result, f.result_detail), ('timeout', 'registration_timeout'))
        self.assertIsNone(f.latency_ms)
        self.assertFalse(tr.ready)
        feed(tr, [L(45, 'Registration accept received'),
                  L(45, 'Initial Registration is successful', 'info'),
                  L(45.2, 'PDU Session establishment is successful PSI[1]', 'info')])
        self.assertIsNone(f.latency_ms)           # still timeout, accept not attached
        self.assertEqual(len(f.late_events), 3)
        self.assertTrue(tr.ready)                 # UE recovered for later triggers

    def test_dereg_timeout_and_no_request(self):
        tr = core.UeTracker(UE1, TO)
        f = self.rereg(tr, 0)
        tr.check_deadlines(BASE + TO['dereg_s'] + 0.1)
        self.assertEqual(f.result_detail, 'dereg_timeout')
        tr2 = core.UeTracker(UE1, TO)
        f2 = tr2.open_flow('initial', 0, BASE, BASE)
        tr2.check_deadlines(BASE + TO['initial_request_s'] + 0.1)
        self.assertEqual(f2.result_detail, 'no_registration_request')

    def test_gate_timeout_fails_and_blocks(self):
        tr = core.UeTracker(UE1, TO)
        f = self.rereg(tr, 0)
        feed(tr, [L(0.1, '[REREG-GATE] Waiting for old RRC release'),
                  L(0.1, 'De-registration is successful', 'info'),
                  L(5.1, '[REREG-GATE] No RRC release within 5s; blocked', 'error')])
        self.assertEqual((f.result, f.result_detail), ('failed', 'gate_timeout'))
        self.assertFalse(tr.ready)

    def test_pdu_timeout(self):
        tr = core.UeTracker(UE1, TO)
        f = tr.open_flow('initial', 0, BASE, BASE)
        feed(tr, [L(1, 'Sending Initial Registration'),
                  L(1.2, 'Registration accept received'),
                  L(1.2, 'Initial Registration is successful', 'info')])
        tr.check_deadlines(BASE + 1.2 + TO['pdu_s'] + 0.1)
        self.assertEqual(f.result_detail, 'pdu_timeout')
        self.assertAlmostEqual(f.latency_ms, 200.0, places=0)   # accept recorded


class ScheduleWindowTests(unittest.TestCase):
    def test_slots_counts_and_stagger(self):
        imsis = core.imsi_list(UE1, 10)
        s = core.build_slots(imsis, 0.0, BASE, 1.0, 10.0, 300.0)
        self.assertEqual(len(s), 300)
        self.assertEqual(sum(x.k == 0 for x in s), 10)
        u3 = [x for x in s if x.ue == imsis[3]]
        self.assertEqual([x.planned_mono for x in u3[:3]], [3.0, 13.0, 23.0])
        self.assertTrue(all(x.planned_mono < 300.0 for x in s))
        # N=3 stagger 3.333 s: UE2 last slot 6.666+290 = 296.666 < 300
        s3 = core.build_slots(core.imsi_list(UE1, 3), 0.0, BASE, 3.333, 10.0, 300.0)
        self.assertEqual(len(s3), 90)

    def test_window_boundaries(self):
        mk = lambda t: core.Flow('x', UE1, 'rereg', 1, BASE, BASE, attempts=[(BASE + t, '')])
        self.assertTrue(core.in_window(mk(0.0), BASE, 300))
        self.assertTrue(core.in_window(mk(299.999), BASE, 300))
        self.assertFalse(core.in_window(mk(300.0), BASE, 300))
        # no Request: counted by planned time
        self.assertTrue(core.in_window(core.Flow('y', UE1, 'rereg', 1, BASE + 5, BASE + 5), BASE, 300))
        self.assertFalse(core.in_window(core.Flow('z', UE1, 'rereg', 1, BASE + 300, BASE + 300), BASE, 300))

    def test_summary_denominators(self):
        s = core.build_slots([UE1], 0.0, BASE, 10.0, 10.0, 30.0)
        s[0].status = s[1].status = 'executed'
        s[1].actual_mono = s[1].planned_mono + 0.002
        s[2].status, s[2].reason = 'skipped', 'ue_not_recovered:flow_in_progress'
        ok = core.Flow('a', UE1, 'initial', 0, BASE, BASE, attempts=[(BASE + 1, '')],
                       accept=BASE + 1.1, result='success')
        to = core.Flow('b', UE1, 'rereg', 1, BASE + 10, BASE + 10,
                       attempts=[(BASE + 10.2, '')], result='timeout',
                       result_detail='registration_timeout')
        summ = core.summarize(s, [ok, to], BASE, 30)
        self.assertEqual(summ['schedule']['planned_total'], 3)
        self.assertEqual(summ['schedule']['skipped'], {'ue_not_recovered:flow_in_progress': 1})
        self.assertEqual(summ['window_all']['flows'], 2)
        self.assertEqual(summ['window_all']['no_accept'], 1)
        self.assertEqual(summ['window_all']['latency_ms_accepted_only']['n'], 1)
        self.assertAlmostEqual(summ['schedule']['trigger_lateness_ms']['max'], 2.0, places=3)


class LoadAndGateTests(unittest.TestCase):
    def test_limited_service_ue_flagged_and_startup_triggers_counted(self):
        imsis = core.imsi_list(UE1, 2)
        trs = {u: core.UeTracker(u, TO) for u in imsis}
        slots = core.build_slots(imsis, 0.0, BASE, 5.0, 10.0, 20.0)   # 4 slots
        # UE0 powers on at 0, registers, gets 2 triggers; UE1 stuck LIMITED
        for u in imsis:
            trs[u].open_flow('initial', 0, BASE, BASE)
        feed(trs[imsis[0]], [L(0.0, 'UE switches to state [MM-DEREGISTERED/PLMN-SEARCH]', 'info', ue=imsis[0]),
                             L(0.1, 'Sending Initial Registration', ue=imsis[0]),
                             L(0.12, 'Registration accept received', ue=imsis[0])], imsis[0])
        feed(trs[imsis[1]], [L(5.0, 'UE switches to state [MM-DEREGISTERED/PLMN-SEARCH]', 'info', ue=imsis[1]),
                             L(5.0, 'UE switches to state [MM-DEREGISTERED/LIMITED-SERVICE]', 'info', ue=imsis[1])], imsis[1])
        # loop end = last power-on (5.0) + stagger (5.0) = 10.0 -> trigger planned at 10 is NOT before it
        s1 = [x for x in slots if x.k == 1 and x.ue == imsis[0]][0]
        f = trs[imsis[0]].open_flow('rereg', 1, s1.planned_wall, s1.planned_wall)
        s1.status, s1.flow_id = 'executed', f.flow_id
        f.dereg_start = s1.planned_wall + 0.700           # delayed 700 ms
        for x in slots:
            if x.k == 0:
                x.status = 'executed'
        flows = [fl for t in trs.values() for fl in t.flows]
        summ = core.summarize(slots, flows, BASE, 20.0, trs, 5.0, 50.0)
        self.assertTrue(summ['load']['load_deviation'])
        self.assertEqual(summ['load']['ues_never_registered'], [imsis[1]])
        self.assertEqual(summ['load']['ues_entered_limited_service'], [imsis[1]])
        self.assertEqual(summ['schedule']['triggers_planned_during_startup_loop'], 0)
        self.assertFalse(summ['schedule_gate']['pass'])            # 700 ms counted, not hidden
        self.assertEqual(summ['flags'], ['schedule_gate_failed', 'load_deviation'])
        # move loop end later: trigger becomes 'during startup loop' but still in the gate
        trs[imsis[1]].power_on = BASE + 6.0
        summ2 = core.summarize(slots, flows, BASE, 20.0, trs, 5.0, 50.0)
        self.assertEqual(summ2['schedule']['triggers_planned_during_startup_loop'], 1)
        self.assertFalse(summ2['schedule_gate']['pass'])


if __name__ == '__main__':
    unittest.main()
