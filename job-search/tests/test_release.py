import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

TOOL = Path(__file__).resolve().parents[1] / 'tools/export_release.py'
spec = importlib.util.spec_from_file_location('release_builder', TOOL)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_release_allowlist_never_copies_unlisted_private_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / 'safe.py').write_text('print("hello")\n')
            (project / 'private.sqlite3').write_bytes(b'sensitive data')
            output = project / 'release.zip'
            with patch.object(release, 'PROJECT', project), patch.object(release, 'FILES', ['safe.py']), patch.object(release, 'GENERATED', {}):
                release.build(output)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(set(archive.namelist()), {'job-hub/safe.py', 'job-hub/MANIFEST.json'})
                manifest = json.loads(archive.read('job-hub/MANIFEST.json'))
                self.assertFalse(manifest['privateDataIncluded'])

    def test_release_rejects_symlinks_and_known_private_contact_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / 'career').mkdir()
            (project / 'career/contact-details.json').write_text(json.dumps(dict(email='private.person@example.invalid')))
            file = project / 'safe.py'
            file.write_text('private.person@example.invalid')
            with patch.object(release, 'PROJECT', project), patch.object(release, 'FILES', ['safe.py']), patch.object(release, 'GENERATED', {}):
                with self.assertRaises(ValueError):
                    release.build(project / 'release.zip')
                file.unlink()
                file.symlink_to(project / 'career/contact-details.json')
                with self.assertRaises(ValueError):
                    release.build(project / 'release.zip')

    def test_release_files_exclude_legacy_starter_and_host_private_configuration(self):
        self.assertFalse(any('portable-job-search' in name or '/data/' in name or '/server/' in name or '/integration/' in name for name in release.FILES))
        self.assertNotIn('AGENTS.md', release.FILES)
        self.assertIn('AGENTS.md', release.GENERATED)


if __name__ == '__main__':
    unittest.main()
