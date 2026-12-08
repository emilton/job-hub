"""Disposable-store tests; never edit career sources or launch a real generation."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API_PATH = Path(__file__).resolve().parents[1] / 'app' / 'api.py'
spec = importlib.util.spec_from_file_location('test_job_search_api', API_PATH)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class DeferredThread:
    calls = []

    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args


    def start(self):
        self.calls.append((self.target, self.args))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        self.root = self.project / 'job-search'
        self.root.mkdir()
        (self.root / 'prompts').mkdir()
        (self.root / 'prompts' / 'run-search.txt').write_text('Search both registers. Context: {{CONTEXT_PATH}}. Feed: {{FEED_PATH}}. Date: {{TODAY}}.')
        (self.project / 'career' / 'applications').mkdir(parents=True)
        (self.project / 'career' / 'evidence.md').write_text('Candidate-edited evidence of multidisciplinary interface reviews.')
        (self.project / 'preferences.json').write_text(json.dumps({
            'model_version': 'test', 'explicit_preferences': {
                'work': {'description': 'Systems work'},
                'compensation': {'annual_base_salary_minimum_usd': 140000},
                'commute': {'one_way_minutes_preferred_less_than': 40, 'arrival_window_local': 'Weekdays 08:00–09:00'}}}))
        self.patches = [patch.object(api, 'ROOT', self.root), patch.object(api, 'PROJECT', self.project),
                        patch.object(api, 'DB_PATH', self.root / 'data' / 'jobs.sqlite3')]
        for item in self.patches:
            item.start()
        api.INITIALIZED.clear()
        api.RUNNING.clear()
        DeferredThread.calls.clear()
        self.job = dict(id='test-123', employer='Example Engineering', title='Systems Engineer', requisition='123',
                        sourceUrl='https://careers.example.test/jobs/123', applicationUrl='https://careers.example.test/jobs/123/apply',
                        mapsUrl=None, appliedOn=None, highlight='Physical systems integration')
        self.feed = dict(checkedOn='2026-10-27', summary='One researched opening.', jobs=[self.job])

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def ingest(self, feed=None, filename='research.json'):
        path = self.project / filename
        path.write_text(json.dumps(feed if feed is not None else self.feed))
        return api.import_feed(path)

    def only(self):
        return api.state()['jobs'][0]

    def test_registers_share_identity_and_research_preserves_placement_and_user_actions(self):
        self.make_package()
        self.ingest()
        job = self.only()
        original_documents = job['documents']
        self.assertEqual(len(original_documents), 3)
        api.change_star(dict(id=job['id'], starred=True, revision=job['revision']))
        job = self.only()
        api.change_status(dict(id=job['id'], status='applied', revision=job['revision']))
        other = copy.deepcopy(self.feed)
        other['jobs'][0].update(id='different-id', register='other', explorationReason='A design stretch.')
        self.assertEqual(self.ingest(other, 'cross-register-duplicate.json')['inserted'], 0)
        self.assertEqual(len(api.state()['jobs']), 1)
        job = self.only()
        self.assertEqual(job['register'], 'main')
        self.assertTrue(job['starred'])
        self.assertEqual(job['status'], 'applied')
        self.assertEqual(job['documents'], original_documents)
        new = copy.deepcopy(self.feed)
        new['jobs'][0].update(id='other-124', requisition='124', sourceUrl='https://careers.example.test/jobs/124',
                              applicationUrl='https://careers.example.test/jobs/124/apply', register='other', explorationReason='Design a new physical product; CAD is a stretch.')
        counts = self.ingest(new, 'other-new.json')
        self.assertEqual(counts['addedOther'], 1)
        self.assertEqual(counts['addedMain'], 0)
        legacy = copy.deepcopy(new)
        legacy['jobs'][0].pop('register')
        legacy['jobs'][0].pop('explorationReason')
        legacy['summary'] = 'Legacy feed refresh.'
        self.ingest(legacy, 'other-legacy.json')
        saved = next(j for j in api.state()['jobs'] if j['id'] == 'other-124')
        self.assertEqual(saved['register'], 'other')
        self.assertIn('CAD', saved['explorationReason'])
        self.assertEqual(next(j for j in api.export_context()['jobs'] if j['id'] == saved['id'])['register'], 'other')
        bad = copy.deepcopy(new)
        bad['jobs'][0]['register'] = 'arbitrary'
        with self.assertRaises(api.Problem):
            self.ingest(bad, 'invalid-register.json')
        bad['jobs'][0]['register'] = 'other'
        bad['jobs'][0].pop('explorationReason')
        with self.assertRaises(api.Problem):
            self.ingest(bad, 'missing-reason.json')

    def queue_search(self):
        with patch.object(api.threading, 'Thread', DeferredThread):
            first = api.start_search({})['searchRun']
            second = api.start_search({})['searchRun']
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(len(DeferredThread.calls), 1)
        return first['id']

    def test_completed_schedule_is_reused_and_manual_search_shares_the_queue(self):
        day = '2026-12-01'
        ident, launch = api.claim_search(day)
        self.assertTrue(launch)
        self.assertEqual(api.claim_search(), (ident, False))
        with self.assertRaises(api.Problem) as context:
            api.claim_search(day)
        self.assertEqual(context.exception.status, 409)
        with api.connect() as db:
            db.execute("UPDATE search_runs SET status='complete' WHERE id=?", (ident,))
        self.assertEqual(api.claim_search(day), (ident, False))
        next_id, launch = api.claim_search('2026-12-02')
        self.assertTrue(launch)
        self.assertNotEqual(next_id, ident)

    def test_search_queue_deduplicates_and_imports_both_registers_atomically(self):
        self.ingest()
        ident = self.queue_search()
        job = self.only()
        feed = copy.deepcopy(self.feed)
        feed.update(checkedOn=api.today(), summary='A new design opportunity after checking both registers.')
        feed['jobs'][0].update(id='other-124', requisition='124', sourceUrl='https://careers.example.test/jobs/124',
                              applicationUrl='https://careers.example.test/jobs/124/apply', register='other', explorationReason='Concept-to-product design; a CAD stretch.')
        def runner(prompt, directory, lock_fd, **kwargs):
            self.assertTrue(kwargs['search'])
            self.assertIn('Search both registers', prompt)
            self.assertTrue((directory / 'register-before.json').is_file())
            (directory / 'feed.json').write_text(json.dumps(feed))
            return dict(summary=feed['summary'], feedWritten=True, searchedBothRegisters=True)
        with patch.object(api, 'run_search_agent', side_effect=runner):
            api.search_worker(ident)
        result = api.state()
        self.assertEqual(result['searchRun']['status'], 'complete')
        self.assertEqual(result['searchRun']['counts']['addedOther'], 1)
        self.assertEqual(len(result['jobs']), 2)
        self.assertEqual(result['freshness']['checkedOn'], api.today())

    def test_failed_search_keeps_register_and_freshness_and_rejects_browser_prompts(self):
        self.ingest()
        for data in ({'prompt':'arbitrary'}, {'path':'/private'}, []):
            with self.assertRaises(api.Problem):
                api.start_search(data)
        ident = self.queue_search()
        def runner(prompt, directory, lock_fd, **kwargs):
            invalid = copy.deepcopy(self.feed)
            invalid['checkedOn'] = api.today()
            invalid['jobs'][0].update(register='other')  # Missing required stretch rationale.
            (directory / 'feed.json').write_text(json.dumps(invalid))
            return dict(summary='Incomplete', feedWritten=True, searchedBothRegisters=True)
        with patch.object(api, 'run_search_agent', side_effect=runner):
            api.search_worker(ident)
        result = api.state()
        self.assertEqual(result['searchRun']['status'], 'failed')
        self.assertEqual(len(result['jobs']), 1)
        self.assertEqual(result['freshness']['checkedOn'], self.feed['checkedOn'])

    def test_successful_empty_search_and_restart_recovery(self):
        self.ingest()
        ident = self.queue_search()
        def runner(prompt, directory, lock_fd, **kwargs):
            (directory / 'feed.json').write_text(json.dumps(dict(checkedOn=api.today(), summary='Both registers searched; no worthwhile new openings.', jobs=[])))
            return dict(summary='No new roles', feedWritten=True, searchedBothRegisters=True)
        with patch.object(api, 'run_search_agent', side_effect=runner):
            api.search_worker(ident)
        result = api.state()
        self.assertEqual(result['searchRun']['status'], 'complete')
        self.assertEqual(result['searchRun']['counts']['inserted'], 0)
        self.assertEqual(len(result['jobs']), 1)
        DeferredThread.calls.clear()
        ident = self.queue_search()
        with api.connect() as db:
            db.execute('UPDATE search_runs SET owner_pid=?,owner_token=? WHERE id=?', (-1, '', ident))
        api.INITIALIZED.clear()
        result = api.state()
        self.assertEqual(result['searchRun']['status'], 'interrupted')

    def test_sandboxed_export_does_not_interrupt_a_live_search_without_process_details(self):
        self.ingest()
        ident = self.queue_search()
        with api.connect() as db:
            db.execute('UPDATE search_runs SET owner_token=? WHERE id=?', ('known-server-start-time', ident))
        api.INITIALIZED.clear()
        with patch.object(api, 'process_token', return_value=''), patch.object(api, 'process_alive', return_value=True), \
                patch.object(api, 'stop_orphan') as stop:
            exported = api.export_context()
            api.initialize()
            stop.assert_not_called()
        self.assertEqual(len(exported['jobs']), 1)
        with api.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM search_runs WHERE id=?', (ident,)).fetchone()['status'], 'queued')

    def test_posting_snapshots_match_the_saved_role_and_remain_plain_text(self):
        self.ingest()
        directory = self.root / 'data' / 'postings'
        directory.mkdir()
        path = directory / (self.job['id'] + '.json')
        self.assertEqual(api.posting_snapshot(self.job['id'])['text'], '')
        record = dict(text='Employer description\n\n<script>untrusted content</script>',
                      url=self.job['sourceUrl'], capturedOn='2026-10-30')
        path.write_text(json.dumps(record))
        result = api.posting_snapshot(self.job['id'])
        self.assertEqual(result['text'], record['text'])
        self.assertEqual(result['capturedOn'], '2026-10-30')
        record['url'] = 'https://other.example.test/unrelated'
        path.write_text(json.dumps(record))
        self.assertEqual(api.posting_snapshot(self.job['id'])['text'], '')
        record['url'] = self.job['sourceUrl']
        record['capturedOn'] = 'bad-date'
        path.write_text(json.dumps(record))
        self.assertEqual(api.posting_snapshot(self.job['id'])['text'], '')
        with self.assertRaises(api.Problem):
            api.posting_snapshot('../private')
        with self.assertRaises(api.Problem):
            api.posting_snapshot('missing-role')
        path.unlink()
        path.symlink_to(self.project / 'career' / 'evidence.md')
        self.assertEqual(api.posting_snapshot(self.job['id'])['text'], '')

    def make_package(self):
        directory = self.project / 'career' / 'applications' / 'example' / '123-2026-10-27'
        directory.mkdir(parents=True)
        config = dict(employer=self.job['employer'], role=self.job['title'], requisition='123',
                      posting_url=self.job['sourceUrl'], filename_stem='Sample_Candidate_Example_123')
        (directory / 'package.json').write_text(json.dumps(config))
        (directory / 'resume.md').write_text('# Candidate\n\nCandidate-edited resume.')
        (directory / 'cover-letter.md').write_text('Candidate cover letter starter; preserve my draft.')
        (directory / 'Sample_Candidate_Example_123_Resume.pdf').write_bytes(b'%PDF-existing-test-fixture')
        return directory





    def test_compact_summary_survives_refresh_without_changing_application_status(self):
        self.ingest()
        job = self.only()
        api.change_status(dict(id=job['id'], status='applied', revision=job['revision']))
        updated = copy.deepcopy(self.feed)
        summary = dict(companySize='51–200', employeeRating='4.5/5 (5 reviews)',
                       basePay='$135K–$190K', description='Leads systems integration.',
                       qualifications=['Engineering degree.', 'Five years of experience.'])
        updated['jobs'][0]['summary'] = summary
        self.ingest(updated, 'summary.json')
        self.assertEqual(self.only()['summary'], summary)
        self.assertEqual(self.only()['status'], 'applied')
        invalid = copy.deepcopy(updated)
        invalid['jobs'][0]['summary']['qualifications'] = 'Not a list'
        with self.assertRaises(api.Problem):
            self.ingest(invalid, 'invalid-summary.json')
        self.assertEqual(self.only()['summary'], summary)

    def test_unconfirmed_pay_keeps_target_out_of_current_and_legacy_summaries(self):
        self.job.update(summary={'basePay': 'Unpublished; $140K base requires confirmation'},
                        assessments={'pay': 'No employer salary is listed. The $140K target remains unconfirmed.'})
        self.ingest()
        self.assertEqual(self.only()['summary']['basePay'], 'Unconfirmed')
        self.assertIn('$140K target', self.only()['assessments']['pay'])
        with api.connect() as db:
            row = api.get_job(db, self.job['id'])
            legacy = json.loads(row['payload'])
            legacy['summary']['basePay'] = '$150K–$175K compensation; base label unconfirmed'
            db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(legacy), self.job['id']))
        self.assertEqual(self.only()['summary']['basePay'], 'Unconfirmed')

        self.job['summary']['basePay'] = 'Starting at $140K'
        self.ingest(filename='published-pay.json')
        self.assertEqual(self.only()['summary']['basePay'], 'Starting at $140K')

    def test_stars_survive_imports_and_keep_description_feedback_and_applied_separate(self):
        feed=copy.deepcopy(self.feed)
        feed['jobs'][0]['summary']={'description':'Integrates a whole physical product.', 'qualifications':['Engineering degree.']}
        self.ingest(feed)
        job=self.only()
        starred=api.change_star(dict(id=job['id'], starred=True, revision=job['revision']))['jobs'][0]
        self.assertTrue(starred['starred'])
        self.assertIsNotNone(starred['starredAt'])
        self.assertEqual(starred['status'],'recommended')
        self.assertIsNone(starred['appliedOn'])
        api.change_status(dict(id=job['id'],status='applied',revision=starred['revision']))
        applied_on=self.only()['appliedOn']
        feed['jobs'][0]['summary']['description']='Updated customer-program responsibilities.'
        feed['jobs'][0]['starred']=False  # Research has no authority over user stars.
        self.ingest(feed,'updated-description.json')
        job=self.only()
        self.assertTrue(job['starred'])
        self.assertEqual(job['status'],'applied')
        self.assertEqual(job['appliedOn'],applied_on)
        feedback=api.export_context()['interestFeedback']
        self.assertEqual(feedback['starredJobs'][0]['whenStarred']['description'],'Integrates a whole physical product.')
        self.assertEqual(feedback['starredJobs'][0]['current']['description'],'Updated customer-program responsibilities.')
        self.assertEqual(feedback['starredJobs'][0]['current']['qualifications'],['Engineering degree.'])
        self.assertEqual(feedback['starredJobs'][0]['status'],'applied')
        api.change_star(dict(id=job['id'],starred=False,revision=job['revision']))
        feedback=api.export_context()['interestFeedback']
        self.assertFalse(self.only()['starred'])
        self.assertEqual(self.only()['appliedOn'],applied_on)
        self.assertEqual(feedback['starredJobs'],[])
        self.assertEqual([event['starred'] for event in feedback['starEvents']],[True,False])
        self.assertEqual(json.loads((api.DB_PATH.parent/'search-feedback.json').read_text()),feedback)

    def test_star_validation_stale_revision_and_noop(self):
        self.ingest()
        for payload in ({'id':self.job['id'],'starred':1,'revision':0},
                        {'id':self.job['id'],'starred':True,'revision':False},
                        {'id':self.job['id'],'starred':True,'revision':0,'description':'Invented feedback'}):
            with self.assertRaises(api.Problem):
                api.change_star(payload)
        job=api.change_star(dict(id=self.job['id'],starred=True,revision=0))['jobs'][0]
        unchanged=api.change_star(dict(id=job['id'],starred=True,revision=job['revision']))['jobs'][0]
        self.assertEqual(unchanged['revision'],job['revision'])
        self.assertEqual(len(api.export_context()['interestFeedback']['starEvents']),1)
        with self.assertRaises(api.Problem) as caught:
            api.change_star(dict(id=job['id'],starred=False,revision=0))
        self.assertEqual(caught.exception.status,409)
        self.assertTrue(self.only()['starred'])

    def resilience_fixture(self, grade=3):
        source = dict(label='Employer evidence', url='https://example.test/annual-report',
                      asOf='2026-06-30', checkedOn='2026-10-27')
        return dict(modelVersion='1.0', assessedOn='2026-10-27', headline='A provisional task/business assessment.',
                    factors={key: dict(grade=grade, rationale='Source-linked judgment.', evidence=[source])
                             for key, _, _ in api.RESILIENCE_FACTORS}, watchItems=['Confirm actual program funding.'])

    def test_resilience_weights_bounds_and_unknowns(self):
        assessment = self.resilience_fixture()
        self.assertEqual(api.resilience_result(assessment)['score']['value'], 75)
        self.assertEqual(api.resilience_result(self.resilience_fixture(0))['score']['value'], 0)
        self.assertEqual(api.resilience_result(self.resilience_fixture(4))['score']['value'], 100)
        assessment['factors']['funding']['grade'] = None
        score = api.resilience_result(assessment)['score']
        self.assertEqual((score['low'], score['high'], score['coverage']), (52, 83, 70))
        self.assertIsNone(score['value'])
        self.assertEqual(api.resilience_result({})['score']['display'], 'Not assessed')
        for invalid in (True, -1, 5, 2.5):
            assessment['factors']['funding']['grade'] = invalid
            with self.assertRaises(api.Problem):
                api.resilience_result(assessment)
        assessment['factors']['funding']['grade'] = 2
        assessment['factors']['funding']['evidence'] = []
        with self.assertRaises(api.Problem):
            api.resilience_result(assessment)

    def test_company_resilience_import_and_older_feed_compatibility(self):
        self.feed['jobs'][0]['company'] = dict(description='Makes industrial equipment.', sector='Industrial',
                                               website='https://example.test', checkedOn='2026-10-27')
        self.feed['jobs'][0]['resilience'] = self.resilience_fixture()
        self.ingest()
        job = self.only()
        api.change_status(dict(id=job['id'], status='applied', revision=job['revision']))
        changed = copy.deepcopy(self.feed)
        del changed['jobs'][0]['company']
        del changed['jobs'][0]['resilience']
        changed['jobs'][0]['highlight'] = 'Posting update from an older-schema feed.'
        self.ingest(changed, 'older-schema.json')
        result = self.only()
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(result['company']['description'], 'Makes industrial equipment.')
        self.assertEqual(result['resilience']['score']['value'], 75)

    def test_logo_path_boundary(self):
        folder = self.root / 'app' / 'logos'
        folder.mkdir(parents=True)
        (folder / 'example.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        self.assertEqual(api.logo_file('example.png').name, 'example.png')
        for name in ('../preferences.json', 'private.json', '%2e%2e.png'):
            with self.assertRaises(api.Problem):
                api.logo_file(name)
        (folder / 'linked.png').symlink_to(self.project / 'preferences.json')
        with self.assertRaises(api.Problem):
            api.logo_file('linked.png')

    def test_import_idempotence_dedup_and_preserved_status(self):
        self.assertEqual(self.ingest()['inserted'], 1)
        self.assertTrue(self.ingest()['skipped'])
        original = self.only()
        api.change_status(dict(id=original['id'], status='applied', revision=original['revision']))
        applied = self.only()
        newer = copy.deepcopy(self.feed)
        newer['checkedOn'] = '2026-10-28'
        newer['jobs'][0].update(id='new-research-id', highlight='Updated work evidence', status='recommended')
        self.assertEqual(self.ingest(newer)['updated'], 1)
        current = self.only()
        self.assertEqual(current['id'], original['id'])
        self.assertEqual(current['status'], 'applied')
        self.assertEqual(current['appliedOn'], applied['appliedOn'])
        self.assertGreater(current['revision'], applied['revision'])
        self.assertEqual(len(api.state()['jobs']), 1)

    def test_unknown_historical_application_date_stays_unknown(self):
        self.feed['jobs'][0]['status'] = 'applied'
        self.ingest()
        self.assertIsNone(self.only()['appliedOn'])

    def test_undo_retains_date_and_event_history(self):
        self.ingest()
        row = self.only()
        api.change_status(dict(id=row['id'], status='applied', revision=row['revision']))
        row = self.only()
        when = row['appliedOn']
        api.change_status(dict(id=row['id'], status='recommended', revision=row['revision']))
        self.assertEqual(self.only()['appliedOn'], when)
        register = api.export_context()
        self.assertEqual([x['new_status'] for x in register['statusEvents']], ['recommended', 'applied', 'recommended'])
        self.assertTrue((api.DB_PATH.parent / 'applied-register.json').is_file())
        self.assertFalse((self.project / 'career' / 'application-tracker.md').exists())

    def test_optimistic_revision_rejects_stale_save(self):
        self.ingest()
        api.change_status(dict(id=self.job['id'], status='applied', revision=0))
        with self.assertRaises(api.Problem) as caught:
            api.change_status(dict(id=self.job['id'], status='recommended', revision=0))
        self.assertEqual(caught.exception.status, 409)

    def test_zero_new_results_advances_freshness_without_removing_jobs(self):
        self.ingest()
        self.ingest(dict(checkedOn='2026-10-28', summary='No new verified matches today.', jobs=[]))
        result = api.state()
        self.assertEqual(result['freshness']['checkedOn'], '2026-10-28')
        self.assertIn('No new', result['freshness']['summary'])
        self.assertEqual(len(result['jobs']), 1)
        self.ingest(dict(checkedOn='2026-10-20', summary='Older evidence', jobs=[]))
        self.assertEqual(api.state()['freshness']['checkedOn'], '2026-10-28')

    def test_out_of_order_research_preserves_new_evidence_and_oldest_recommendation(self):
        self.ingest()
        current = copy.deepcopy(self.feed)
        current['checkedOn'] = '2026-10-29'
        current['jobs'][0].update(checkedOn='2026-10-29', highlight='Fresh verified evidence', recommendedOn='2026-10-29')
        self.ingest(current)
        older = copy.deepcopy(self.feed)
        older['checkedOn'] = '2026-10-20'
        older['jobs'][0].update(checkedOn='2026-10-20', highlight='Stale evidence', recommendedOn='2026-10-20')
        self.ingest(older)
        result = self.only()
        self.assertEqual(result['highlight'], 'Fresh verified evidence')
        self.assertEqual(result['checkedOn'], '2026-10-29')
        self.assertEqual(result['recommendedOn'], '2026-10-20')
        self.assertEqual(api.state()['freshness']['checkedOn'], '2026-10-29')

    def test_import_atomic_validation_and_dedupe_conflict(self):
        self.ingest()
        bad = copy.deepcopy(self.feed)
        bad['jobs'].append(dict(self.job, id='unsafe', sourceUrl='javascript:alert(1)'))
        with self.assertRaises(api.Problem):
            self.ingest(bad)
        self.assertEqual(len(api.state()['jobs']), 1)
        second = dict(self.job, id='other', requisition='456', sourceUrl='https://careers.example.test/jobs/456', applicationUrl='')
        self.ingest(dict(self.feed, jobs=[second]))
        conflict = dict(self.job, sourceUrl=second['sourceUrl'])
        with self.assertRaises(api.Problem):
            self.ingest(dict(self.feed, jobs=[conflict]))
        self.assertEqual(len(api.state()['jobs']), 2)

    def test_six_week_archive_uses_first_recommendation_and_preserves_history(self):
        self.make_package()
        main = dict(self.job, recommendedOn='2026-10-18', checkedOn='2026-11-30')
        other = dict(main, id='other-456', requisition='456', sourceUrl='https://example.test/456',
                     applicationUrl='', register='other', explorationReason='Explore device design.')
        boundary = dict(main, id='at-cutoff', requisition='789', sourceUrl='https://example.test/789',
                        applicationUrl='', recommendedOn='2026-10-19')
        younger = dict(main, id='recent', requisition='101', sourceUrl='https://example.test/101',
                       applicationUrl='', recommendedOn='2026-11-01')
        self.ingest(dict(self.feed, checkedOn='2026-11-30', jobs=[main, other, boundary, younger]))
        api.change_star(dict(id=main['id'], starred=True, revision=0))
        before = api.change_status(dict(id=main['id'], status='applied', revision=1))
        previous = next(j for j in before['jobs'] if j['id'] == main['id'])
        self.assertEqual(api.archive_old_jobs('2026-11-30'), 2)
        self.assertEqual(api.archive_old_jobs('2026-11-30'), 0)
        saved = {j['id']: j for j in api.state()['jobs']}
        archived = saved[main['id']]
        self.assertEqual(archived['status'], 'dismissed')
        self.assertEqual(archived['restoreStatus'], 'applied')
        self.assertEqual(archived['revision'], previous['revision'] + 1)
        for key in ('appliedOn', 'documents', 'starred', 'starredAt', 'checkedOn', 'recommendedOn'):
            self.assertEqual(archived[key], previous[key])
        self.assertEqual((saved[other['id']]['status'], saved[other['id']]['restoreStatus']),
                         ('dismissed', 'recommended'))
        self.assertEqual(saved[boundary['id']]['status'], 'recommended')
        self.assertEqual(saved[younger['id']]['status'], 'recommended')
        exported = json.loads((api.DB_PATH.parent / 'applied-register.json').read_text())
        events = [e for e in exported['statusEvents'] if e['source'] == 'automatic six-week archive']
        self.assertEqual({(e['job_id'], e['old_status'], e['new_status']) for e in events},
                         {(main['id'], 'applied', 'dismissed'), (other['id'], 'recommended', 'dismissed')})
        self.assertEqual(len(events), 2)
        self.assertEqual(api.archive_old_jobs('2026-12-01'), 1)

    def test_archive_uses_chicago_creation_date_if_recommendation_date_is_missing(self):
        self.ingest(dict(self.feed, jobs=[dict(self.job, recommendedOn='')]))
        with api.connect() as db:
            # Still October 18 in Chicago, just before local midnight.
            db.execute('UPDATE jobs SET created_at=?', ('2026-10-19T04:59:00+00:00',))
        self.assertEqual(api.archive_old_jobs('2026-11-29'), 0)
        self.assertEqual(api.archive_old_jobs('2026-11-30'), 1)

    def test_archive_restores_last_status_even_after_undo_applied(self):
        self.ingest()
        def change(status):
            job = self.only()
            return api.change_status(dict(id=job['id'], status=status, revision=job['revision']))['jobs'][0]
        applied_date = change('applied')['appliedOn']
        archived = change('dismissed')
        self.assertEqual(archived['restoreStatus'], 'applied')
        self.assertEqual(change(archived['restoreStatus'])['appliedOn'], applied_date)
        change('recommended')
        archived = change('dismissed')
        self.assertEqual(archived['appliedOn'], applied_date)
        self.assertEqual(archived['restoreStatus'], 'recommended')
        self.assertEqual(change(archived['restoreStatus'])['status'], 'recommended')

    def test_reused_feed_id_cannot_overwrite_a_different_opening(self):
        self.ingest()
        job = self.only()
        api.change_status(dict(id=job['id'], status='dismissed', revision=job['revision']))
        before = api.export_context()
        unrelated = dict(self.job, requisition='456', sourceUrl='https://careers.example.test/jobs/456',
                         applicationUrl='https://careers.example.test/jobs/456/apply')
        valid = dict(unrelated, id='new-789', requisition='789', sourceUrl='https://careers.example.test/jobs/789', applicationUrl='')
        with self.assertRaisesRegex(api.Problem, 'reuses a saved job ID'):
            self.ingest(dict(checkedOn='2026-10-30', summary='Accidental ID reuse.', jobs=[valid, unrelated]))
        after = api.export_context()
        for key in ('jobs', 'statusEvents', 'interestFeedback', 'freshness'):
            self.assertEqual(after[key], before[key])

    def test_alternative_requisitions_resolve_old_aliases_without_changing_user_state(self):
        feed = copy.deepcopy(self.feed)
        feed['jobs'][0].update(requisition='123 / 123-1', register='other', explorationReason='A product-design stretch.')
        self.ingest(feed)
        job = self.only()
        api.change_star(dict(id=job['id'], starred=True, revision=job['revision']))
        job = self.only()
        api.change_status(dict(id=job['id'], status='dismissed', revision=job['revision']))
        # Simulate a store created before alternative requisitions were indexed.
        with api.connect() as db:
            db.execute("DELETE FROM aliases WHERE identity IN ('req:exampleengineering:123','req:exampleengineering:1231')")
        refreshed = copy.deepcopy(self.feed)
        refreshed.update(checkedOn='2026-10-30', summary='Verified a new URL for the saved opening.')
        refreshed['jobs'][0].update(id='new-research-id', requisition='123-1', register='main',
                                     sourceUrl='https://new.example.test/role/123-1', applicationUrl='')
        counts = self.ingest(refreshed)
        self.assertEqual(counts['inserted'], 0)
        self.assertEqual(counts['updated'], 1)
        saved = self.only()
        self.assertEqual(saved['id'], self.job['id'])
        self.assertEqual(saved['register'], 'other')
        self.assertEqual(saved['status'], 'dismissed')
        self.assertTrue(saved['starred'])
        self.assertEqual(len(api.state()['jobs']), 1)

    def test_export_includes_current_freshness_and_search_state(self):
        self.ingest()
        exported = api.export_context()
        self.assertEqual(exported['freshness'], dict(checkedOn=self.feed['checkedOn'], summary=self.feed['summary']))
        self.assertIsNone(exported['searchRun'])
        ident = self.queue_search()
        self.assertEqual(api.export_context()['searchRun']['id'], ident)
        self.assertEqual(api.export_context()['searchRun']['status'], 'queued')

    def test_safe_external_urls(self):
        for value in ('javascript:alert(1)', '/career/private.md', 'file:///etc/passwd',
                      'https://user:secret@example.test/', 'https://example.test/\nattack', 'https://example.test\\evil'):
            with self.subTest(url=value), self.assertRaises(api.Problem):
                api.external_url(value)
        self.assertEqual(api.external_url(None), '')
        self.assertEqual(api.external_url('https://example.test/?q=systems'), 'https://example.test/?q=systems')

    def test_artifact_scope_and_private_notes(self):
        directory = self.make_package()
        self.ingest()
        row = self.only()
        self.assertEqual(len(row['documents']), 3)
        (directory / 'tailoring-notes.md').write_text('Private evidence.')
        with self.assertRaises(api.Problem):
            api.safe_artifact(directory / 'tailoring-notes.md')
        outside = self.project / 'resume.md'
        outside.write_text('private')
        (directory / 'role-descriptions.md').symlink_to(outside)
        with self.assertRaises(api.Problem):
            api.safe_artifact(directory / 'role-descriptions.md')

    def test_packages_require_role_identity_even_when_titles_match(self):
        directory = self.make_package()
        self.assertEqual(api.package_match(self.job), directory)
        different = dict(self.job, id='test-124', requisition='124',
                         sourceUrl='https://careers.example.test/jobs/124', applicationUrl='')
        self.assertIsNone(api.package_match(different))
        self.ingest(dict(self.feed, jobs=[different]))
        self.assertEqual(self.only()['documents'], [])
        self.assertEqual((directory / 'resume.md').read_text(), '# Candidate\n\nCandidate-edited resume.')

    def test_package_requisition_alternatives_and_legacy_folder_boundaries(self):
        directory = self.make_package()
        changed_url = dict(self.job, sourceUrl='https://new.example.test/123-1', applicationUrl='')
        self.assertEqual(api.package_match(dict(changed_url, requisition='123 / 123-1')), directory)
        config = json.loads((directory / 'package.json').read_text())
        config.pop('requisition')
        config.pop('posting_url')
        (directory / 'package.json').write_text(json.dumps(config))
        self.assertEqual(api.package_match(changed_url), directory)
        self.assertIsNone(api.package_match(dict(changed_url, requisition='12')))
        config['requisition'] = '456'
        (directory / 'package.json').write_text(json.dumps(config))
        self.assertIsNone(api.package_match(changed_url))
















    def test_home_point_only_matches_current_commute_origin(self):
        prefs_path = self.project / 'preferences.json'
        prefs = json.loads(prefs_path.read_text())
        address = dict(street='10 Sample Street', city='Sample City', state='IL', postal_code='60001')
        prefs['explicit_preferences']['commute']['origin_address'] = address
        prefs_path.write_text(json.dumps(prefs))
        self.ingest()
        home_path = api.DB_PATH.parent / 'home-map-location.json'
        home_path.write_text(json.dumps(dict(lat=42.0, lng=-88.0, precision='address-point',
                                             addressFingerprint=api.map_origin_fingerprint())))
        self.assertEqual(api.map_home(), dict(lat=42.0, lng=-88.0, approximate=False))
        self.assertNotIn('home', api.state())
        self.assertNotIn('home', api.export_context())
        address['street'] = '11 Sample Street'
        prefs_path.write_text(json.dumps(prefs))
        self.assertIsNone(api.map_home())

    def make_resume_template(self):
        file = self.project / 'career' / 'template.pdf'
        file.write_bytes(b'%PDF-fixture-template')
        settings = api.load_settings()
        settings['resumeLinks'] = [dict(id='b' * 32, label='Template', path=str(file.relative_to(self.project)))]
        api.write_settings(settings)
        return file

    def test_http_security_and_opaque_downloads(self):
        self.make_package()
        self.ingest()
        class Bridge(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def trusted(self):
                return self.headers.get('Host') == '127.0.0.1:' + str(self.server.server_port)

            def headers_out(self, status, mime, length, extra=None):
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(length))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()

            def reply(self, value, status=200):
                body = json.dumps(value).encode()
                self.headers_out(status, 'application/json', len(body))
                self.wfile.write(body)

            def do_GET(self):
                if not api.handle(self, 'GET'):
                    self.reply({'error': 'not found'}, 404)

            def do_POST(self):
                api.handle(self, 'POST')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Bridge)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = 'http://127.0.0.1:' + str(server.server_port)

        def request(path, method='GET', body=None, headers=None):
            data = json.dumps(body).encode() if body is not None else None
            req = Request(origin + path, data=data, method=method, headers=headers or {})
            try:
                response = urlopen(req, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                return response.status, response.headers, response.read()

        try:
            self.assertEqual(request('/api/js/state')[0], 200)
            self.assertEqual(request('/api/js/state', headers={'Host': 'evil.example'})[0], 403)
            self.assertEqual(request('/api/js/map-home', headers={'Host': 'evil.example'})[0], 403)
            self.assertEqual(json.loads(request('/api/js/map-home')[2]), {'home': None})
            payload = dict(id=self.job['id'], status='applied', revision=0)
            self.assertEqual(request('/api/js/status', 'POST', payload, {'Content-Type': 'application/json'})[0], 403)
            self.assertEqual(request('/api/js/status', 'POST', payload,
                                     {'Content-Type': 'application/json', 'Origin': 'https://evil.example'})[0], 403)
            self.assertEqual(request('/api/js/status', 'POST', payload,
                                     {'Content-Type': 'text/plain', 'Origin': api.ORIGIN})[0], 403)
            status, headers, _ = request('/api/js/status', 'POST', payload,
                                         {'Content-Type': 'application/json', 'Origin': api.ORIGIN})
            self.assertEqual(status, 200)
            self.assertIsNone(headers.get('Access-Control-Allow-Origin'))
            resume_file = self.make_resume_template()
            status, headers, body = request('/api/js/resume/' + 'b' * 32)
            self.assertEqual(status, 200)
            self.assertIn('inline;', headers.get('Content-Disposition'))
            self.assertEqual(body, resume_file.read_bytes())
            self.assertEqual(request('/js/resumes/' + resume_file.name)[0], 200)
            self.assertEqual(request('/js/resumes/../../preferences.json')[0], 404)
            self.assertEqual(request('/api/js/file/../../preferences.json')[0], 404)
            self.assertEqual(request('/js/../../career/contact-details.json')[0], 404)
            self.assertEqual(request('/api/js/file/' + 'a' * 32)[0], 404)
            document = self.only()['documents'][0]
            status, headers, body = request(document['url'])
            self.assertEqual(status, 200)
            self.assertIn('attachment;', headers.get('Content-Disposition'))
            self.assertTrue(body)
            status, _, _ = request('/api/js/status', 'POST', {'payload': 'x' * 66000},
                                    {'Content-Type': 'application/json', 'Origin': api.ORIGIN})
            self.assertEqual(status, 413)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
