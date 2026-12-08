"""Onboarding, feedback and release boundaries; all records are disposable."""
import base64
import copy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_api
api = test_api.api


class ProfileTests(unittest.TestCase):
    setUp = test_api.StoreTests.setUp
    tearDown = test_api.StoreTests.tearDown
    ingest = test_api.StoreTests.ingest

    def fresh(self):
        (self.project / 'preferences.json').unlink()
        return api.state()

    def draft(self, **changes):
        value = dict(revision=0, jobDetails='Design public spaces and urban transport', salaryTarget=95000,
                     commuteOrigin='Toronto, ON', currency='CAD', timezone='America/Toronto',
                     resumeUpload=dict(name='resume.md', content=base64.b64encode(b'Candidate factual resume').decode()))
        value.update(changes)
        return value

    def test_clean_install_starts_empty_and_requires_onboarding(self):
        state = self.fresh()
        self.assertFalse(state['settings']['completed'])
        self.assertFalse(state['jobs'])
        self.assertEqual(state['freshness']['scheduleStatus'], 'Manual')
        with self.assertRaises(api.Problem):
            api.claim_search()

    def test_resume_and_profile_persist_without_assuming_profession_or_geography(self):
        self.fresh()
        result = api.save_settings(self.draft())
        self.assertTrue(result['settings']['completed'])
        self.assertIn('CAD 95,000', result['profile']['baseTarget'])
        self.assertEqual(result['settings']['timezone'], 'America/Toronto')
        self.assertEqual(result['settings']['resume']['name'], 'resume.md')
        self.assertNotIn('path', result['settings']['resume'])
        self.assertEqual(api.saved_resume(result['settings']['resume']['id']).read_bytes(), b'Candidate factual resume')
        self.assertFalse(result['searchRun'])  # only the explicit setup submit starts the initial run
        with self.assertRaises(api.Problem):
            api.saved_resume('../../preferences.json')

    def test_profile_conflicts_do_not_drop_other_window_edits(self):
        self.fresh()
        api.save_settings(self.draft())
        with self.assertRaises(api.Problem) as error:
            api.save_settings(self.draft(jobDetails='stale window'))
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(api.load_settings()['jobDetails'], 'Design public spaces and urban transport')

    def test_invalid_profile_or_upload_does_not_complete_onboarding(self):
        self.fresh()
        for changes in [dict(jobDetails=''), dict(salaryTarget=float('nan')), dict(salaryTarget=-1),
                        dict(salaryMinimum=100000), dict(timezone='Unknown/Zone'), dict(resumeUpload=None),
                        dict(currency='CA'), dict(resumeUpload=dict(name='../resume.md', content='YQ==')),
                        dict(resumeUpload=dict(name='resume.pdf', content='YQ==')),
                        dict(resumeUpload=dict(name='resume.docx', content='YQ==')),
                        dict(resumeUpload=dict(name='resume.exe', content='YQ==')),
                        dict(resumeUpload=dict(name='resume.txt', content='not base64!'))]:
            with self.subTest(changes=changes):
                with self.assertRaises(api.Problem):
                    api.save_settings(self.draft(**changes))
                self.assertFalse(api.load_settings()['completed'])

    def test_profile_cannot_change_beneath_active_search(self):
        self.fresh()
        api.save_settings(self.draft())
        api.claim_search()
        with self.assertRaises(api.Problem) as error:
            api.save_settings(dict(revision=1, jobDetails='Changed work'))
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(api.load_settings()['revision'], 1)

    def test_private_migration_preserves_existing_choices_and_has_no_reimport(self):
        self.ingest()
        state = api.state()
        self.assertTrue(state['settings']['completed'])
        self.assertEqual(state['settings']['salaryTarget'], 140000)
        self.assertEqual(state['settings']['commuteMinutes'], 40)
        with api.connect() as db:
            row = db.execute('SELECT * FROM jobs').fetchone()
        api.change_star(dict(id=row['id'], starred=True, revision=0))
        self.assertTrue(api.state()['jobs'][0]['starred'])
        api.write_settings(dict(api.load_settings(), salaryTarget=150000))
        self.assertEqual(api.state()['settings']['salaryTarget'], 150000)
        self.assertEqual(api.load_settings()['autoArchiveWeeks'], 6)

    def test_active_stars_and_applications_change_feedback_independently(self):
        self.ingest()
        job = api.state()['jobs'][0]
        api.change_status(dict(id=job['id'], status='applied', revision=job['revision']))
        feedback = api.export_context()['interestFeedback']
        self.assertEqual(len(feedback['appliedJobs']), 1)
        self.assertEqual(feedback['appliedJobs'][0]['current']['work'], 'Unknown')
        self.assertFalse(feedback['starredJobs'])
        job = api.state()['jobs'][0]
        api.change_star(dict(id=job['id'], starred=True, revision=job['revision']))
        job = api.state()['jobs'][0]
        api.change_status(dict(id=job['id'], status='recommended', revision=job['revision']))
        feedback = api.export_context()['interestFeedback']
        self.assertFalse(feedback['appliedJobs'])
        self.assertEqual(len(feedback['starredJobs']), 1)
        job = api.state()['jobs'][0]
        api.change_star(dict(id=job['id'], starred=False, revision=job['revision']))
        self.assertFalse(api.export_context()['interestFeedback']['starredJobs'])
        self.assertIn('never override explicit', api.export_context()['searchProfile']['learningPolicy'])

    def test_manual_search_accepts_more_than_eight_findings_and_preserves_all(self):
        self.ingest()
        ident, _ = api.claim_search()
        jobs = []
        for i in range(24):
            job = dict(self.job, id=f'new-{i}', requisition=str(i), sourceUrl=f'https://example.test/jobs/{i}',
                       applicationUrl=f'https://example.test/jobs/{i}/apply', register='other' if i % 2 else 'main')
            if i % 2:
                job['explorationReason'] = 'Adjacent work with a training gap.'
            jobs.append(job)
        def runner(prompt, directory, lock_fd, **kwargs):
            (directory / 'feed.json').write_text(json.dumps(dict(checkedOn=api.today(), summary='24 verified roles', jobs=jobs)))
            return dict(feedWritten=True, searchedBothRegisters=True, summary='Finished')
        with patch.object(api, 'run_search_agent', side_effect=runner):
            api.search_worker(ident)
        state = api.state()
        self.assertEqual(state['searchRun']['status'], 'complete')
        self.assertEqual(state['searchRun']['counts']['inserted'], 24)
        self.assertEqual(len(state['jobs']), 25)

    def test_new_install_does_not_auto_archive_jobs_or_enable_timer(self):
        self.fresh()
        api.save_settings(self.draft())
        self.ingest()
        self.assertEqual(api.archive_old_jobs('2027-12-01'), 0)
        self.assertEqual(len(api.state()['jobs']), 1)

    def test_changed_origin_invalidates_verified_home_point(self):
        self.fresh()
        api.save_settings(self.draft())
        point = dict(lat=43.65, lng=-79.38, precision='address-point', addressFingerprint=api.map_origin_fingerprint())
        (api.DB_PATH.parent / 'home-map-location.json').write_text(json.dumps(point))
        self.assertTrue(api.map_home())
        api.save_settings(dict(revision=1, commuteOrigin='Ottawa, ON'))
        self.assertIsNone(api.map_home())

    def test_claude_command_keeps_permissions_and_validates_structured_result(self):
        self.fresh()
        api.save_settings(self.draft())
        ident, _ = api.claim_search()
        directory = api.DB_PATH.parent / 'runs' / ident
        directory.mkdir(parents=True)
        executable = self.project / 'claude'
        executable.write_text('#!/usr/bin/env python3\nimport json,sys\nsys.stdin.read()\nprint(json.dumps({"structured_output":{"feedWritten":True,"searchedBothRegisters":True,"summary":"Finished"}}))\n')
        executable.chmod(0o700)
        with patch.dict(os.environ, {'JOB_SEARCH_PROVIDER':'claude'}), patch.object(api.shutil, 'which', return_value=str(executable)):
            with api.generation_lock() as lock:
                result = api.run_search_agent('Read current context.', directory, lock)
        self.assertTrue(result['feedWritten'])
        self.assertTrue((directory / 'result.json').is_file())



    def test_city_label_hides_precise_origin_and_saves_preserve_it(self):
        self.fresh()
        precise = '100 Fictional Avenue, Toronto, ON'
        api.save_settings(self.draft(commuteOrigin=precise))
        saved = api.load_settings()
        saved['commuteOriginLabel'] = 'Toronto, ON'
        api.write_settings(saved)
        fingerprint = api.map_origin_fingerprint()
        public = api.public_settings()
        self.assertEqual(public['commuteOrigin'], 'Toronto, ON')
        self.assertNotIn(precise, json.dumps(public))
        self.assertNotIn('commuteOriginLabel', public)
        api.save_settings(dict(revision=1, commuteOrigin=public['commuteOrigin'], salaryTarget=100000))
        self.assertEqual(api.load_settings()['commuteOrigin'], precise)
        self.assertEqual(api.map_origin_fingerprint(), fingerprint)
        api.save_settings(dict(revision=2, commuteOrigin='Ottawa, ON'))
        self.assertEqual(api.load_settings()['commuteOrigin'], 'Ottawa, ON')
        self.assertEqual(api.load_settings()['commuteOriginLabel'], '')
        self.assertNotEqual(api.map_origin_fingerprint(), fingerprint)


if __name__ == '__main__':
    unittest.main()
