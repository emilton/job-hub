"""Local rolling job search; private records stay outside distribution exports.

The host supplies trusted(), reply(), and headers_out(), as for pmp-study.
Application downloads use opaque artifact IDs. Résumé downloads use saved opaque IDs. Research feeds never supply filesystem paths or instructions.
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import base64
import io
import zipfile
import hashlib
import fcntl
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parent
DB_PATH = ROOT / 'data' / 'jobs.sqlite3'
ORIGIN = os.environ.get('JOB_SEARCH_ORIGIN', 'http://127.0.0.1:8766')
CODEX = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
SEARCH_TIMEOUT = 1800
MUTEX = threading.RLock()
INITIALIZED = set()
RUNNING = set()
PROCESS_ID = os.getpid()
STATUSES = {'recommended', 'applied', 'dismissed'}
ASSESSMENTS = ('work', 'people', 'pay', 'commute', 'attendance', 'eligibility', 'qualifications')
KINDS = {'resume': ('resume.md', '_Resume.pdf', 'Résumé'),
         'cover-letter': ('cover-letter.md', '_Cover_Letter.pdf', 'Cover letter')}
RESILIENCE_FACTORS = (('demand', 'Demand durability', 30), ('funding', 'Funding strength', 30),
                      ('role', 'Role durability', 20), ('ai', 'AI task resilience', 20))


class Problem(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status
        super().__init__(message)


def register_origins():
    aliases = os.environ.get('JOB_SEARCH_ALIAS_ORIGINS', '').split()
    return {ORIGIN, *aliases}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def today():
    return datetime.now(ZoneInfo(load_settings()['timezone'])).date().isoformat()


def text(value, label, maximum=20000):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
        raise Problem(f'Invalid {label}.')
    return value.strip()


def external_url(value, label='external URL'):
    value = text('' if value is None else value, label, 4096)
    if not value:
        return ''
    try:
        p = urlsplit(value)
        if p.scheme.lower() not in ('http', 'https') or not p.hostname or p.username or p.password:
            raise ValueError()
        if any(ord(c) < 33 or c == '\\' for c in value):
            raise ValueError()
        p.port
    except ValueError:
        raise Problem(f'Invalid {label}; use an HTTP or HTTPS link.')
    return value


def canonical_url(value):
    if not value:
        return ''
    p = urlsplit(value)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith('utm_') and k.lower() not in ('source', 'ref', 'refid', 'trackingid')]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/'), urlencode(sorted(query)), ''))


def normalize(value):
    return re.sub(r'[^a-z0-9]', '', value.casefold())


def checked_date(value, label):
    value = text('' if value is None else value, label, 10)
    if value:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise Problem(f'Invalid {label}; use YYYY-MM-DD.')
    return value


def resilience_model():
    return dict(version='1.0', horizon='Next 2–3 years',
                description='A working comparison index, not a probability of keeping a job. Higher is more resilient. Grades and weights are engineering judgments, not a validated forecasting model.',
                factors=[dict(id=k, label=label, weight=weight) for k, label, weight in RESILIENCE_FACTORS],
                anchors=['0 · severe evidenced exposure', '1 · exposed', '2 · mixed',
                         '3 · comparatively durable', '4 · unusually strong supported case'],
                unknowns='Unknown factors are not scored as neutral. The range gives them every possible grade from 0 to 4; it is not a statistical confidence interval. Compare the breakdown before relying on a total.',
                preference='Sector interests come from your saved profile. Sector labels do not earn points by themselves.',
                sources=[dict(label='ILO: task exposure and job transformation', url='https://www.ilo.org/publications/generative-ai-and-jobs-refined-global-index-occupational-exposure'),
                         dict(label='GAO: defense programs retain delivery and funding risks', url='https://www.gao.gov/products/gao-26-108457')])


def normalize_resilience(raw):
    if not isinstance(raw, dict):
        raise Problem('Invalid resilience assessment.')
    version = raw.get('modelVersion', '1.0')
    if version != '1.0':
        raise Problem('Unsupported resilience model.')
    factors = raw.get('factors', {})
    if not isinstance(factors, dict) or set(factors) - {k for k, _, _ in RESILIENCE_FACTORS}:
        raise Problem('Invalid resilience factors.')
    result = dict(modelVersion=version, assessedOn=checked_date(raw.get('assessedOn', ''), 'resilience assessment date'),
                  headline=text(raw.get('headline', ''), 'resilience headline', 1000), factors={})
    for key, _, _ in RESILIENCE_FACTORS:
        item = factors.get(key, {})
        if not isinstance(item, dict):
            raise Problem('Invalid resilience factor.')
        grade = item.get('grade')
        if grade is not None and (type(grade) is not int or not 0 <= grade <= 4):
            raise Problem('Resilience grades must be integers from 0 to 4, or unknown.')
        rationale = text(item.get('rationale', ''), 'resilience rationale', 2500)
        evidence = item.get('evidence', [])
        if not isinstance(evidence, list) or len(evidence) > 15:
            raise Problem('Invalid resilience evidence.')
        sources = []
        for source in evidence:
            if not isinstance(source, dict):
                raise Problem('Invalid resilience source.')
            url = external_url(source.get('url', ''), 'resilience source URL')
            if not url:
                raise Problem('A resilience source needs a public URL.')
            sources.append(dict(label=text(source.get('label', ''), 'source label', 300), url=url,
                                asOf=text(source.get('asOf', 'Undated'), 'source date', 150),
                                checkedOn=checked_date(source.get('checkedOn', ''), 'source check date')))
        if grade is not None and (not rationale or not sources or not result['assessedOn']):
            raise Problem('Every scored factor needs a rationale, source and assessment date.')
        result['factors'][key] = dict(grade=grade, rationale=rationale, evidence=sources)
    watch = raw.get('watchItems', [])
    if not isinstance(watch, list) or len(watch) > 10:
        raise Problem('Invalid resilience watch items.')
    result['watchItems'] = [text(item, 'resilience watch item', 1000) for item in watch]
    return result


def resilience_result(raw):
    result = normalize_resilience(raw or {})
    points, unknown, assessed = 0, 0, 0
    for key, _, weight in RESILIENCE_FACTORS:
        grade = result['factors'][key]['grade']
        if grade is None:
            unknown += weight
        else:
            points += weight * grade / 4
            assessed += 1
    low, high = (math.floor(points), math.ceil(points + unknown)) if unknown else (round(points), round(points))
    result['score'] = dict(low=low, high=high, value=low if not unknown else None,
                           coverage=100 - unknown, assessedFactors=assessed, totalFactors=4,
                           display='Not assessed' if not assessed else f'{low}/100' if not unknown else f'{low}–{high}/100',
                           status='Not assessed' if not assessed else 'Provisional' if not unknown else 'Partial evidence')
    return result


def logo_file(name):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,95}\.(svg|png|gif|webp|jpg|jpeg)', name):
        raise Problem('Logo not found.', 404)
    path = ROOT / 'app' / 'logos' / name
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to((ROOT / 'app').resolve()):
        raise Problem('Logo not found.', 404)
    return path


def base_pay_summary(value):
    """Use a consistent label when the summary identifies base pay as missing."""
    missing = r'^(?:employer\s+)?(?:unknown|unconfirmed|unpublished|not (?:available|disclosed|listed|posted|published)|no (?:base |numeric )?(?:pay|salary))\b'
    unclear_base = r'\b(?:base(?: (?:label|component|pay|salary))? (?:unconfirmed|unknown|not (?:specified|stated|confirmed))|confirm (?:the )?base(?:[ /·;,.]|$))'
    if not value or re.search(f'{missing}|{unclear_base}', value, re.IGNORECASE):
        return 'Unconfirmed'
    return value


def normalize_job(raw, feed_date):
    if not isinstance(raw, dict):
        raise Problem('Each job must be an object.')
    job = {}
    for key in ('employer', 'title', 'requisition', 'location', 'postingStatus',
                'highlight', 'uncertainty', 'nextQuestion'):
        job[key] = text(raw.get(key, ''), key)
    if not job['employer'] or not job['title']:
        raise Problem('Each job needs an employer and title.')
    for key in ('sourceUrl', 'applicationUrl', 'reviewUrl', 'mapsUrl'):
        job[key] = external_url(raw.get(key, ''), key)
    if not job['sourceUrl'] and not job['applicationUrl']:
        raise Problem('Each job needs a posting or application URL.')
    for key in ('checkedOn', 'recommendedOn'):
        job[key] = checked_date(raw.get(key, feed_date), key)
    for key, fields in (('size', ('label', 'detail', 'sourceUrl')),
                        ('rating', ('display', 'detail', 'url', 'checkedOn'))):
        value = raw.get(key, {})
        if not isinstance(value, dict):
            raise Problem(f'Invalid {key}.')
        job[key] = {field: (external_url(value.get(field, ''), f'{key}.{field}')
                           if field.lower().endswith('url') else
                           checked_date(value.get(field, ''), f'{key}.{field}')
                           if field == 'checkedOn' else text(value.get(field, ''), f'{key}.{field}'))
                    for field in fields}
    value = raw.get('assessments', {})
    if not isinstance(value, dict):
        raise Problem('Invalid assessments.')
    job['assessments'] = {key: text(value.get(key, 'Unknown'), f'assessments.{key}') for key in ASSESSMENTS}
    summary = raw.get('summary', {})
    if not isinstance(summary, dict):
        raise Problem('Invalid job summary.')
    job['summary'] = {key: text(summary.get(key, ''), f'summary.{key}', 2000)
                      for key in ('companySize', 'employeeRating', 'basePay', 'description')}
    job['summary']['basePay'] = base_pay_summary(job['summary']['basePay'])
    qualifications = summary.get('qualifications', [])
    if not isinstance(qualifications, list) or len(qualifications) > 20:
        raise Problem('Invalid listed qualifications.')
    job['summary']['qualifications'] = [text(item, 'listed qualification', 1000) for item in qualifications]
    if 'register' in raw:
        if raw['register'] not in ('main', 'other'):
            raise Problem('Register must be main or other.')
        job['register'] = raw['register']
    if 'explorationReason' in raw:
        job['explorationReason'] = text(raw['explorationReason'], 'exploration reason', 2000)
    if job.get('register') == 'other' and not job.get('explorationReason'):
        raise Problem('Other Positions needs a short explanation of the opportunity and stretch.')
    company = raw.get('company', {})
    if not isinstance(company, dict):
        raise Problem('Invalid company description.')
    job['company'] = {key: text(company.get(key, ''), f'company.{key}', 2000)
                      for key in ('description', 'sector', 'asOf', 'logoAsset')}
    job['company'].update(website=external_url(company.get('website', ''), 'company website'),
                          logoUrl=external_url(company.get('logoUrl', ''), 'company logo source'),
                          checkedOn=checked_date(company.get('checkedOn', ''), 'company check date'))
    if job['company']['logoAsset'] and not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,95}\.(svg|png|gif|webp|jpg|jpeg)', job['company']['logoAsset']):
        raise Problem('Invalid local company logo.')
    job['resilience'] = normalize_resilience(raw.get('resilience', {}))
    # Older feeds can refresh a posting without erasing independently maintained
    # company/resilience research. Explicitly supplied fields still replace it.
    for optional in ('company', 'resilience'):
        if optional not in raw:
            job.pop(optional, None)
    evidence = raw.get('evidence', [])
    if not isinstance(evidence, list) or len(evidence) > 100:
        raise Problem('Invalid evidence list.')
    job['evidence'] = []
    for item in evidence:
        if not isinstance(item, dict):
            raise Problem('Invalid evidence item.')
        job['evidence'].append(dict(label=text(item.get('label', ''), 'evidence label'),
                                   url=external_url(item.get('url', ''), 'evidence URL'),
                                   note=text(item.get('note', ''), 'evidence note'),
                                   checkedOn=checked_date(item.get('checkedOn', feed_date), 'evidence check date')))
    ident = raw.get('id', '')
    if ident and (not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}', ident)):
        raise Problem('Invalid job ID.')
    job['id'] = ident
    # Feed status is used only on first insertion; subsequent research never undoes user actions.
    status = raw.get('status', 'recommended')
    if not isinstance(status, str) or status not in STATUSES:
        raise Problem('Invalid initial job status.')
    job['status'] = status
    job['appliedOn'] = checked_date(raw.get('appliedOn', ''), 'application date')
    return job


def requisitions(value):
    """Keep composite legacy keys and explicit slash-separated alternatives."""
    return {key for part in [value, *re.split(r'\s+/\s+', value)] if (key := normalize(part))}


def identities(job):
    keys = []
    for requisition in sorted(requisitions(job['requisition'])):
        keys.append('req:' + normalize(job['employer']) + ':' + requisition)
    for key in ('sourceUrl', 'applicationUrl'):
        if job[key]:
            keys.append('url:' + canonical_url(job[key]))
    return list(dict.fromkeys(keys))


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
          CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL,
            applied_on TEXT, revision INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS aliases (
            identity TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id));
          CREATE TABLE IF NOT EXISTS imports (
            digest TEXT PRIMARY KEY, source TEXT NOT NULL, imported_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS status_events (
            id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
            old_status TEXT, new_status TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS job_stars (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id), starred INTEGER NOT NULL CHECK(starred IN (0,1)),
            starred_at TEXT, snapshot TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS star_events (
            id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
            starred INTEGER NOT NULL CHECK(starred IN (0,1)), at TEXT NOT NULL, snapshot TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), kind TEXT NOT NULL,
            status TEXT NOT NULL, message TEXT NOT NULL, error TEXT,
            started_at TEXT, ended_at TEXT, package_path TEXT NOT NULL, created_at TEXT NOT NULL,
            owner_pid INTEGER, runner_pid INTEGER, owner_token TEXT);
          CREATE UNIQUE INDEX IF NOT EXISTS one_active_generation ON runs((1))
            WHERE status IN ('queued','running');
          CREATE TABLE IF NOT EXISTS artifacts (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), kind TEXT NOT NULL,
            label TEXT NOT NULL, path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS preparations (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), kind TEXT NOT NULL,
            status TEXT NOT NULL, message TEXT NOT NULL, error TEXT, result TEXT,
            answers TEXT NOT NULL DEFAULT '{}', notes TEXT NOT NULL DEFAULT '',
            revision INTEGER NOT NULL DEFAULT 0, fingerprint TEXT NOT NULL, job_payload TEXT NOT NULL,
            started_at TEXT, ended_at TEXT, created_at TEXT NOT NULL,
            owner_pid INTEGER, runner_pid INTEGER, owner_token TEXT);
          CREATE UNIQUE INDEX IF NOT EXISTS one_active_preparation ON preparations((1))
            WHERE status IN ('queued','running');
          CREATE TABLE IF NOT EXISTS search_runs (
            id TEXT PRIMARY KEY, status TEXT NOT NULL, message TEXT NOT NULL, error TEXT,
            created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, counts TEXT,
            owner_pid INTEGER, runner_pid INTEGER, owner_token TEXT);
          CREATE UNIQUE INDEX IF NOT EXISTS one_active_search ON search_runs((1))
            WHERE status IN ('queued','running');
        ''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(runs)')}
        for column in ('owner_pid', 'runner_pid'):
            if column not in columns:
                db.execute('ALTER TABLE runs ADD COLUMN ' + column + ' INTEGER')
        if 'owner_token' not in columns:
            db.execute('ALTER TABLE runs ADD COLUMN owner_token TEXT')
        for column in ('preparation_id', 'preparation_snapshot'):
            if column not in columns:
                db.execute('ALTER TABLE runs ADD COLUMN ' + column + ' TEXT')
        search_columns = {row['name'] for row in db.execute('PRAGMA table_info(search_runs)')}
        if 'scheduled_on' not in search_columns:
            db.execute('ALTER TABLE search_runs ADD COLUMN scheduled_on TEXT')
        with db:
            yield db
    finally:
        db.close()


def process_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def process_token(pid):
    if not process_alive(pid):
        return ''
    try:
        result = subprocess.run(['ps', '-p', str(pid), '-o', 'lstart='], capture_output=True, text=True, timeout=5)
        return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ''


def stop_orphan(row):
    """Terminate only a known CLI process whose arguments contain this unique run path."""
    pid = row['runner_pid']
    if not process_alive(pid):
        return
    result_path = str(DB_PATH.parent / 'runs' / row['id'] / 'result.json')
    command = subprocess.run(['ps', '-p', str(pid), '-o', 'args='], capture_output=True, text=True, timeout=5)
    if result_path not in command.stdout or not any(name in command.stdout.lower() for name in ('codex', 'claude')):
        return  # PID was reused; never signal an unrelated process.
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    if process_alive(pid):
        # Keep the record active while a confirmed orphan shuts down; a later state call retries.
        raise Problem('An interrupted document process is still stopping. Retry shortly.', 409)


def initialize():
    key = str(DB_PATH.resolve())
    with MUTEX:
        if key not in INITIALIZED:
            with connect() as db:
                for table in ('runs', 'preparations', 'search_runs'):
                    for row in db.execute(f"SELECT * FROM {table} WHERE status IN ('queued','running')").fetchall():
                        # A daily importer must leave live server work alone.
                        token = process_token(row['owner_pid'])
                        # Sandboxed research may see the PID but lack permission to
                        # inspect its start time. Missing evidence is not a restart.
                        if process_alive(row['owner_pid']) and (not row['owner_token'] or not token or token == row['owner_token']):
                            continue
                        stop_orphan(row)
                        db.execute(f"UPDATE {table} SET status='interrupted', ended_at=?, message=?, error=? WHERE id=?",
                                   (now(), 'Preparation was interrupted; retry when ready.',
                                    'The local server restarted before this run completed.', row['id']))
            INITIALIZED.add(key)


def import_feed(path):
    """Validate the complete feed before updating; durable browser state always wins."""
    path = Path(path)
    body = path.read_bytes()
    if len(body) > 5_000_000:
        raise Problem('Research feed exceeds 5 MB.')
    digest = hashlib.sha256(body).hexdigest()
    try:
        feed = json.loads(body)
    except (ValueError, UnicodeError):
        raise Problem('Research feed is not valid JSON.')
    if not isinstance(feed, dict) or not isinstance(feed.get('jobs'), list) or len(feed['jobs']) > 1000:
        raise Problem('Research feed needs a jobs array of at most 1,000 roles.')
    feed_date = checked_date(feed.get('checkedOn', ''), 'feed check date')
    summary = text(feed.get('summary', ''), 'feed summary')
    jobs = [normalize_job(item, feed_date) for item in feed['jobs']]
    initialize()
    counts = dict(inserted=0, updated=0, skipped=False, addedMain=0, addedOther=0)
    with MUTEX, connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM imports WHERE digest=?', (digest,)).fetchone():
            return dict(counts, skipped=True)
        # Derive current identities as well as reading historical aliases. This
        # also recognizes alternative requisitions in older stores without a
        # data migration or changing existing IDs and user actions.
        job_identities = {row['id']: set(identities(json.loads(row['payload'])))
                          for row in db.execute('SELECT id,payload FROM jobs')}
        for alias in db.execute('SELECT identity,job_id FROM aliases'):
            job_identities[alias['job_id']].add(alias['identity'])
        identity_jobs = {}
        for ident, keys in job_identities.items():
            for key in keys:
                identity_jobs.setdefault(key, set()).add(ident)
        for job in jobs:
            keys = identities(job)
            matches = set()
            if job['id'] in job_identities:
                if not job_identities[job['id']].intersection(keys):
                    raise Problem('Feed reuses a saved job ID for a different opening; correct the identity before importing.')
                matches.add(job['id'])
            for identity in keys:
                matches.update(identity_jobs.get(identity, ()))
            if len(matches) > 1:
                raise Problem('Feed identities refer to different saved jobs; reconcile before importing.')
            ident = next(iter(matches), None) or job['id'] or 'job-' + hashlib.sha256(keys[0].encode()).hexdigest()[:20]
            row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            payload = {k: v for k, v in job.items() if k not in ('id', 'status', 'appliedOn')}
            stamp = now()
            if row:
                old = json.loads(row['payload'])
                for optional in ('company', 'resilience', 'register', 'explorationReason'):
                    if optional not in payload and optional in old:
                        payload[optional] = old[optional]
                # Discovery cannot move an existing opening into the other register.
                # Both registers share identity, stars, documents and dispositions.
                if payload.get('register', 'main') != old.get('register', 'main'):
                    payload['register'] = old.get('register', 'main')
                    if 'explorationReason' in old:
                        payload['explorationReason'] = old['explorationReason']
                    else:
                        payload.pop('explorationReason', None)
                dates = [value for value in (old.get('recommendedOn'), payload.get('recommendedOn')) if value]
                first_recommended = min(dates) if dates else ''
                # A changed old seed must not replace newer verified research.
                if payload.get('checkedOn', '') < old.get('checkedOn', ''):
                    payload = dict(old)
                payload['recommendedOn'] = first_recommended
                if payload != old:
                    db.execute('UPDATE jobs SET payload=?,revision=revision+1,updated_at=? WHERE id=?',
                               (json.dumps(payload), stamp, ident))
                    counts['updated'] += 1
            else:
                applied_on = job['appliedOn'] or None
                db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)',
                           (ident, json.dumps(payload), job['status'], applied_on, 0, stamp, stamp))
                db.execute('INSERT INTO status_events(job_id,old_status,new_status,at,source) VALUES (?,?,?,?,?)',
                           (ident, None, job['status'], stamp, 'initial research import'))
                counts['inserted'] += 1
                counts['addedOther' if payload.get('register') == 'other' else 'addedMain'] += 1
            for identity in keys:
                db.execute('INSERT OR IGNORE INTO aliases VALUES (?,?)', (identity, ident))
                identity_jobs.setdefault(identity, set()).add(ident)
            job_identities.setdefault(ident, set()).update(keys)
        db.execute('INSERT INTO imports VALUES (?,?,?)', (digest, str(path), now()))
        previous = db.execute("SELECT value FROM metadata WHERE key='checkedOn'").fetchone()
        if previous is None or feed_date >= previous['value']:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('checkedOn', feed_date))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('summary', summary))
    export_register()
    return counts


def refresh_seeds():
    initialize()
    for path in sorted((ROOT / 'data').glob('seed-*.json')):
        import_feed(path)


def get_job(db, ident):
    if not isinstance(ident, str):
        raise Problem('Missing job ID.')
    row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
    if row is None:
        raise Problem('Job not found.', 404)
    return row


def default_settings():
    return dict(schemaVersion=1, revision=0, completed=False, name='', jobDetails='',
                salaryTarget=None, salaryMinimum=None, currency='USD', salaryPeriod='year',
                commuteOrigin='', commuteOriginLabel='', commuteMinutes=None, arrivalWindow='', timezone='UTC',
                geography='', workplace='Flexible', onsiteDays='', travel='', sectors='',
                people='', workStyle='', exclusions='', eligibility='', exploration='',
                additionalPreferences='', resume=None, resumeLinks=[], contextFiles=[],
                applicationGuidance='Use the saved résumé and candidate-edited sources. Preserve factual limits and ask useful role-specific questions.',
                autoArchiveWeeks=None, mapView=None)


def load_settings():
    path = DB_PATH.parent / 'profile.json'
    if path.is_file():
        return dict(default_settings(), **json.loads(path.read_text()))
    return default_settings()


def write_settings(value):
    path = DB_PATH.parent / 'profile.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name('.profile-' + uuid.uuid4().hex + '.tmp')
    try:
        scratch.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        scratch.chmod(0o600)
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def migrate_settings():
    """One-time private migration. Never package these saved values with the code."""
    with MUTEX:
        if (DB_PATH.parent / 'profile.json').exists():
            return load_settings()
        legacy = PROJECT / 'preferences.json'
        if not legacy.is_file():
            return default_settings()
        prefs = json.loads(legacy.read_text())
        explicit = prefs.get('explicit_preferences', {})
        commute = explicit.get('commute', {})
        settings = default_settings()
        settings.update(completed=True, salaryTarget=explicit.get('compensation', {}).get('annual_base_salary_minimum_usd'),
                        salaryMinimum=explicit.get('compensation', {}).get('annual_base_salary_minimum_usd'),
                        jobDetails='; '.join(filter(None, [explicit.get('work', {}).get('description', ''), ', '.join(prefs.get('search_strategy', {}).get('primary_role_families', []))])),
                        geography='; '.join(filter(None, [explicit.get('job_location', {}).get('discovery_priority', ''), explicit.get('job_location', {}).get('fully_remote', '')])),
                        people='; '.join(explicit.get('people', {}).get('confirmed_aspects', [])),
                        workStyle='; '.join(prefs.get('role_design_preferences', {}).get('prioritize', [])),
                        exploration=explicit.get('other_positions_register', {}).get('description', ''),
                        commuteOrigin=commute.get('reference_location', ''),
                        commuteMinutes=commute.get('one_way_minutes_preferred_less_than'),
                        arrivalWindow=commute.get('arrival_window_local', ''), timezone='America/Chicago',
                        exclusions=', '.join(prefs.get('employer_exclusions', {}).get('companies', [])),
                        additionalPreferences='The private context files preserve the full existing search preferences, evidence, and practical constraints.',
                        contextFiles=[str(p.relative_to(PROJECT)) for p in [
                            PROJECT / 'search-profile.md', legacy, PROJECT / 'context/job-hunter/ROLE.md',
                            PROJECT / 'context/job-hunter/search-process.md', PROJECT / 'career/README.md',
                            PROJECT / 'career/career-profile.md', PROJECT / 'career/application-tracker.md',
                            PROJECT / 'notes/preference-history.md'] if p.is_file()],
                        autoArchiveWeeks=6)
        resume_links = []
        for file in sorted((PROJECT / 'career/general-resumes/role-based').glob('*/*.pdf')):
            if not file.name.endswith('_Resume.pdf'):
                continue
            label = file.parent.name.replace('-', ' ').title()
            resume_links.append(dict(id=uuid.uuid4().hex, label=label, path=str(file.relative_to(PROJECT))))
        order = {'technical-program-management': 0, 'systems-engineering': 1, 'electrical-engineering': 2}
        resume_links.sort(key=lambda item: order.get(Path(item['path']).parent.name, 3))
        settings['resumeLinks'] = resume_links
        if resume_links:
            settings['resume'] = dict(resume_links[0], name=Path(resume_links[0]['path']).name)
            settings['applicationGuidance'] = 'For new material, follow the saved résumé selection guide in career/README.md and use the current crosswalk column matching the role’s main deliverable. Start revisions from the candidate-edited application package. Follow context/writing/TW_PROJECT.md and the project application skill.'
        write_settings(settings)
        return settings


def public_settings():
    settings = migrate_settings()
    result = {key: value for key, value in settings.items() if key not in ('resume', 'resumeLinks', 'contextFiles', 'commuteOriginLabel')}
    result['commuteOrigin'] = settings.get('commuteOriginLabel') or settings['commuteOrigin']
    result['resume'] = {key: settings['resume'].get(key) for key in ('id', 'name')} if settings['resume'] else None
    result['resumeLinks'] = [dict(id=item['id'], label=item['label'], url='/api/js/resume/' + item['id'])
                             for item in settings['resumeLinks']]
    return result


def save_settings(data):
    allowed = {'revision', 'name', 'jobDetails', 'salaryTarget', 'salaryMinimum', 'currency', 'salaryPeriod',
               'commuteOrigin', 'commuteMinutes', 'arrivalWindow', 'timezone', 'geography', 'workplace',
               'onsiteDays', 'travel', 'sectors', 'people', 'workStyle', 'exclusions', 'eligibility',
               'exploration', 'additionalPreferences', 'resumeUpload'}
    if set(data) - allowed or type(data.get('revision')) is not int:
        raise Problem('Invalid search profile.')
    with MUTEX, connect() as db:
        # Do not replace preferences beneath an active search; its snapshot must stay consistent.
        if db.execute("SELECT 1 FROM search_runs WHERE status IN ('queued','running')").fetchone():
            raise Problem('Wait for the active search to finish before editing preferences.', 409)
        old = migrate_settings()
        if data['revision'] != old['revision']:
            raise Problem('Your profile changed in another window. Reopen Search preferences and retry.', 409)
        value = dict(old)
        for key in allowed - {'revision', 'resumeUpload', 'salaryTarget', 'salaryMinimum', 'commuteMinutes'}:
            if key in data:
                entry = text(data[key], key, 12000)
                if key == 'commuteOrigin':
                    # An unchanged city label must not overwrite the private route origin.
                    if old.get('commuteOriginLabel') and entry == old['commuteOriginLabel']:
                        continue
                    value['commuteOriginLabel'] = ''
                value[key] = entry
        for key in ('salaryTarget', 'salaryMinimum', 'commuteMinutes'):
            if key in data:
                number = data[key]
                if number is not None and (type(number) not in (int, float) or not math.isfinite(number) or not 0 < number <= (1440 if key == 'commuteMinutes' else 1_000_000_000)):
                    raise Problem('Enter a positive salary or commute value, or leave it blank.')
                value[key] = number
        if not value['jobDetails'] or not value['commuteOrigin'] or value['salaryTarget'] is None:
            raise Problem('Add the work you want, salary target, and commute origin.')
        if not re.fullmatch(r'[A-Z]{3}', value['currency']) or value['salaryPeriod'] not in ('year', 'hour'):
            raise Problem('Choose a three-letter currency and annual or hourly pay.')
        if value['workplace'] not in ('Flexible', 'Onsite', 'Hybrid', 'Remote'):
            raise Problem('Invalid workplace preference.')
        try:
            ZoneInfo(value['timezone'])
        except (ValueError, KeyError):
            raise Problem('Use a valid timezone such as America/New_York or Europe/London.')
        if value['salaryMinimum'] is not None and value['salaryMinimum'] > value['salaryTarget']:
            raise Problem('The minimum base salary must not exceed the target.')
        upload = data.get('resumeUpload')
        saved_file = None
        if upload is not None:
            if not isinstance(upload, dict) or set(upload) != {'name', 'content'}:
                raise Problem('Invalid résumé upload.')
            name = text(upload['name'], 'résumé filename', 200)
            suffix = Path(name).suffix.lower()
            if suffix not in ('.pdf', '.docx', '.txt', '.md') or '/' in name or '\\' in name:
                raise Problem('Upload a PDF, DOCX, TXT, or Markdown résumé.')
            try:
                body = base64.b64decode(upload['content'], validate=True)
            except (ValueError, TypeError):
                raise Problem('Invalid résumé upload encoding.')
            if not body or len(body) > 8_000_000:
                raise Problem('The résumé must be between 1 byte and 8 MB.')
            if suffix == '.pdf' and not body.startswith(b'%PDF-'):
                raise Problem('The uploaded file is not a PDF.')
            if suffix == '.docx':
                try:
                    with zipfile.ZipFile(io.BytesIO(body)) as archive:
                        if 'word/document.xml' not in archive.namelist() or sum(item.file_size for item in archive.infolist()) > 50_000_000:
                            raise ValueError()
                except (ValueError, zipfile.BadZipFile):
                    raise Problem('The uploaded file is not a supported DOCX document.')
            if suffix in ('.txt', '.md'):
                try:
                    body.decode('utf-8')
                except UnicodeError:
                    raise Problem('Text résumés must use UTF-8 encoding.')
            ident = uuid.uuid4().hex
            saved_file = DB_PATH.parent / 'resumes' / (ident + suffix)
            saved_file.parent.mkdir(parents=True, exist_ok=True)
            resume = dict(id=ident, name=name, label='Résumé', path=str(saved_file.relative_to(PROJECT)))
            value['resume'] = resume
            # Keep existing official templates; a replacement upload is the current factual source.
            value['resumeLinks'] = [item for item in old['resumeLinks'] if item.get('label') != 'Résumé'] + [resume]
        if not value['resume']:
            raise Problem('Upload a résumé before starting your search.')
        if value['commuteOrigin'] != old['commuteOrigin']:
            value['mapView'] = None
        value.update(completed=True, revision=old['revision'] + 1, updatedAt=now())
        try:
            if saved_file:
                saved_file.write_bytes(body)
                saved_file.chmod(0o600)
            write_settings(value)
        except Exception:
            if saved_file:
                saved_file.unlink(missing_ok=True)
            raise
    return state()


def saved_resume(ident):
    settings = migrate_settings()
    record = next((item for item in settings['resumeLinks'] if item['id'] == ident), None)
    if not record:
        raise Problem('Résumé not found.', 404)
    file = (PROJECT / record['path']).resolve()
    if not file.is_relative_to(PROJECT.resolve()) or not file.is_file() or file.suffix.lower() not in ('.pdf', '.docx', '.txt', '.md'):
        raise Problem('Résumé unavailable.', 404)
    return file


def search_profile_context():
    settings = migrate_settings()
    return dict(explicitPreferences=settings,
                learningPolicy='Current stars and current Applied roles are positive examples of work content, never evidence of qualifications or endorsement of every attribute. Count a role once when both starred and applied. Unstar and undo Applied remove their respective active signals. Archiving is not a dislike; an archived application is historical, not an active preference. Inferred patterns never override explicit requirements. Recompute from current evidence every run.')


def profile():
    settings = migrate_settings()
    minimum = settings['salaryMinimum']
    target = settings['salaryTarget']
    amount = f"{settings['currency']} {target:,.0f} / {settings['salaryPeriod']} target" if target else 'Not set'
    if minimum:
        amount += f"; minimum {minimum:,.0f}"
    minutes = settings['commuteMinutes']
    return dict(version=str(settings['revision']), baseTarget=amount,
                commuteTarget=f'Under {minutes:g} minutes one way' if minutes else 'Discuss commute per role',
                arrivalWindow=settings['arrivalWindow'] or 'Not specified', scope=settings['jobDetails'],
                resilience='Assess demand, funding, role durability and AI task exposure separately from personal interest.')


def map_origin_fingerprint():
    settings = migrate_settings()
    legacy = PROJECT / 'preferences.json'
    prefs = json.loads(legacy.read_text()) if legacy.is_file() else {}
    commute = prefs.get('explicit_preferences', {}).get('commute', {})
    if settings['commuteOrigin'] != commute.get('reference_location', '') or 'origin_address' not in commute:
        return hashlib.sha256(settings['commuteOrigin'].strip().casefold().encode()).hexdigest()
    address = commute['origin_address']
    parts = [' '.join(address[key].casefold().split()) for key in ('street', 'city', 'state', 'postal_code')]
    if not all(parts):
        raise ValueError('Incomplete commute origin')
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def map_home():
    """Only expose the saved point to the local map. The address stays on disk."""
    try:
        point = json.loads((DB_PATH.parent / 'home-map-location.json').read_text())
        if point['addressFingerprint'] != map_origin_fingerprint():
            return None
        lat, lng, precision = point['lat'], point['lng'], point['precision']
        if (type(lat) in (int, float) and type(lng) in (int, float)
                and -85 <= lat <= 85 and -180 <= lng <= 180
                and precision in ('address-point', 'street-range')):
            return dict(lat=lat, lng=lng, approximate=precision == 'street-range')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def check_live_workspace():
    settings = ROOT / 'integration' / 'automation.json'
    if settings.is_file():
        config = json.loads(settings.read_text())
        if config.get('kind') == 'systemd-user-timer' and str(PROJECT) != config['projectPath']:
            raise SystemExit(f"The live Job Search project is {config['projectPath']} on {config['host']}. Open {config['website']}")


def schedule():
    path = ROOT / 'integration' / 'automation.json'
    if not path.is_file():
        return dict(schedule='Run search whenever you want new findings', scheduleStatus='Manual')
    try:
        info = json.loads(path.read_text())
        return dict(schedule=str(info.get('schedule', info.get('name', 'Daily research'))),
                    scheduleStatus=str(info.get('scheduleStatus', info.get('status', 'Unknown'))))
    except (OSError, ValueError, TypeError):
        return dict(schedule='Daily research', scheduleStatus='Registration unavailable')


def safe_artifact(path):
    path = Path(path).resolve()
    root = (PROJECT / 'career' / 'applications').resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise Problem('Document is unavailable.', 404)
    if path.suffix.lower() == '.md':
        allowed = path.name in ('resume.md', 'cover-letter.md', 'role-descriptions.md')
    else:
        allowed = path.suffix.lower() == '.pdf' and path.name.endswith(('_Resume.pdf', '_Cover_Letter.pdf', '_Application.pdf'))
    if not allowed:
        raise Problem('This file is private or is not an application document.', 404)
    return path


def package_match(job):
    """Use declared role identity; never choose a package merely by employer."""
    root = PROJECT / 'career' / 'applications'
    matches = []
    for path in root.glob('*/*/package.json'):
        try:
            config = json.loads(path.read_text())
            if not isinstance(config, dict):
                continue
            posting = external_url(config.get('posting_url', ''))
            same_url = posting and canonical_url(posting) in {canonical_url(job.get(k, '')) for k in ('sourceUrl', 'applicationUrl')}
            same_employer = normalize(config.get('employer', '')) == normalize(job['employer'])
            declared_req = str(config.get('requisition') or '')
            same_req = bool(requisitions(declared_req).intersection(requisitions(job.get('requisition', ''))))
            # Older packages put requisition only in the folder or filename stem.
            # Respect boundaries: 123 must never select the package for 1234.
            folder_req = not declared_req and any(
                path.parent.name.casefold().startswith(part.casefold() + '-')
                for part in re.split(r'\s+/\s+', job.get('requisition', '')) if part)
            rank = 3 if same_url else 2 if same_employer and same_req else 1 if same_employer and folder_req else 0
            if rank:
                matches.append((rank, path.parent))
        except (OSError, ValueError, TypeError, AttributeError, Problem):
            continue
    return max(matches)[1] if matches else None


def register_artifact(db, job_id, kind, label, path):
    path = safe_artifact(path)
    row = db.execute('SELECT id FROM artifacts WHERE path=?', (str(path),)).fetchone()
    ident = row['id'] if row else uuid.uuid4().hex
    db.execute('INSERT OR IGNORE INTO artifacts VALUES (?,?,?,?,?,?)',
               (ident, job_id, kind, label, str(path), now()))
    return ident


def discover_documents(db, row):
    job = json.loads(row['payload'])
    directory = package_match(job)
    if directory is None:
        return
    try:
        config = json.loads((directory / 'package.json').read_text())
        stem = config.get('filename_stem', '')
        if not isinstance(stem, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', stem):
            return
        for kind, (source, suffix, label) in KINDS.items():
            # Initial approved package discovery only. Generated drafts become public
            # exclusively through the successful independent-validation path.
            if db.execute('SELECT 1 FROM runs WHERE job_id=? AND kind=?', (row['id'], kind)).fetchone():
                continue
            for name, display in ((source, label + ' editable source'), (stem + suffix, label + ' PDF')):
                path = directory / name
                if path.is_file():
                    register_artifact(db, row['id'], kind, display, path)
        path = directory / 'role-descriptions.md'
        if path.is_file() and not db.execute('SELECT 1 FROM runs WHERE job_id=?', (row['id'],)).fetchone():
            register_artifact(db, row['id'], 'role-descriptions', 'Employment-history text', path)
    except (OSError, ValueError, TypeError, Problem):
        logging.warning('Could not register an existing application document for %s', row['id'])


def public_job(db, row):
    out = json.loads(row['payload'])
    summary = out.setdefault('summary', {})
    summary['basePay'] = base_pay_summary(summary.get('basePay', ''))
    out.setdefault('register', 'main')
    out.update(id=row['id'], status=row['status'], appliedOn=row['applied_on'], revision=row['revision'])
    if row['status'] == 'dismissed':
        event = db.execute("""SELECT old_status FROM status_events
                              WHERE job_id=? AND new_status='dismissed' ORDER BY id DESC LIMIT 1""",
                           (row['id'],)).fetchone()
        out['restoreStatus'] = 'applied' if event and event['old_status'] == 'applied' else 'recommended'
    star = db.execute('SELECT * FROM job_stars WHERE job_id=?', (row['id'],)).fetchone()
    out.update(starred=bool(star and star['starred']), starredAt=star['starred_at'] if star else None)
    out['resilience'] = resilience_result(out.get('resilience', {}))
    company = out.setdefault('company', {})
    company['logo'] = ''
    if company.get('logoAsset'):
        try:
            logo_file(company['logoAsset'])
            company['logo'] = '/js/logos/' + company['logoAsset']
        except Problem:
            pass
    documents = []
    for item in db.execute('SELECT * FROM artifacts WHERE job_id=? ORDER BY kind,label', (row['id'],)):
        try:
            ensure_artifact_ready(db, item)
            safe_artifact(item['path'])
            documents.append(dict(kind=item['kind'], label=item['label'], url='/api/js/file/' + item['id']))
        except Problem:
            pass
    out['documents'] = documents
    out['generation'] = [dict(id=item['id'], kind=item['kind'], status=item['status'], message=item['message'],
                              error=item['error'], startedAt=item['started_at'], endedAt=item['ended_at'])
                         for item in db.execute('SELECT * FROM runs WHERE job_id=? ORDER BY created_at DESC,rowid DESC LIMIT 20', (row['id'],))]
    return out


def ensure_artifact_ready(db, artifact):
    """A saved URL must never bypass the latest generation's validation gate."""
    if artifact['kind'] in KINDS:
        row = db.execute('SELECT status FROM runs WHERE job_id=? AND kind=? ORDER BY created_at DESC,rowid DESC LIMIT 1',
                         (artifact['job_id'], artifact['kind'])).fetchone()
    else:
        row = db.execute("SELECT status FROM runs WHERE job_id=? AND status!='complete' ORDER BY created_at DESC,rowid DESC LIMIT 1",
                         (artifact['job_id'],)).fetchone()
    if row and row['status'] != 'complete':
        raise Problem('This document is being prepared or needs review; retry generation before downloading.', 409)


def public_search_run(row):
    if row is None:
        return None
    return dict(id=row['id'], status=row['status'], message=row['message'], error=row['error'],
                createdAt=row['created_at'], startedAt=row['started_at'], endedAt=row['ended_at'],
                counts=json.loads(row['counts'] or '{}'))


def search_schema():
    return dict(type='object', additionalProperties=False,
                required=['summary', 'feedWritten', 'searchedBothRegisters'],
                properties=dict(summary=dict(type='string'), feedWritten=dict(type='boolean'),
                                searchedBothRegisters=dict(type='boolean')))


def search_worker(ident):
    try:
        with generation_lock() as lock_fd:
            with MUTEX, connect() as db:
                row = db.execute('SELECT * FROM search_runs WHERE id=?', (ident,)).fetchone()
                if row is None or row['status'] != 'queued':
                    return
                db.execute("UPDATE search_runs SET status='running',started_at=?,message=? WHERE id=?",
                           (now(), 'Searching Main Positions and Other Positions using your saved profile, stars and applications…', ident))
            run_dir = DB_PATH.parent / 'runs' / ident
            run_dir.mkdir(parents=True, exist_ok=True)
            context_path = run_dir / 'register-before.json'
            context_path.write_text(json.dumps(export_context(), ensure_ascii=False, indent=2))
            feed_path = run_dir / 'feed.json'
            scheduled = row['scheduled_on']
            weekly = bool(scheduled and date.fromisoformat(scheduled).weekday() == 0)
            template = (ROOT / 'prompts' / 'run-search.txt').read_text()
            if scheduled:
                template = template.replace('This is a user-clicked search', 'This is the scheduled search')
                template += '\n' + (ROOT / 'prompts' / 'scheduled-search.txt').read_text()
            if weekly:
                template += '\nReview active leads and document the weekly research in reports/{{TODAY}}-weekly-job-search.md with supporting dated evidence in sources/. Follow any saved completion deadline.\n'
            prompt = template.replace('{{PROJECT}}', str(PROJECT)).replace('{{CONTEXT_PATH}}', str(context_path)).replace(
                '{{FEED_PATH}}', str(feed_path)).replace('{{TODAY}}', today())
            (run_dir / 'request.txt').write_text(prompt)
            result = run_search_agent(prompt, run_dir, lock_fd, search=True, weekly=weekly)
            if not isinstance(result, dict) or result.get('feedWritten') is not True or result.get('searchedBothRegisters') is not True:
                raise RuntimeError('The search did not finish both registers with a verified feed. Existing roles are unchanged; retry when ready.')
            if feed_path.is_symlink() or not feed_path.is_file() or feed_path.stat().st_size > 5_000_000:
                raise RuntimeError('Search returned no valid research feed. Existing roles are unchanged.')
            feed = json.loads(feed_path.read_text())
            if not isinstance(feed, dict) or not isinstance(feed.get('jobs'), list) or len(feed['jobs']) > 1000:
                raise RuntimeError('Search returned an invalid feed or exceeded the 1,000-role import safety limit. Existing roles are unchanged.')
            if feed.get('checkedOn') != today():
                raise RuntimeError('The search feed has no current check date. Existing roles are unchanged; retry.')
            if weekly:
                report = PROJECT / 'reports' / f'{scheduled}-weekly-job-search.md'
                evidence = (PROJECT / 'sources').glob(f'*{scheduled}*')
                if not report.is_file() or not report.stat().st_size or not any(p.is_file() and p.stat().st_size for p in evidence):
                    raise RuntimeError('The Monday report or its supporting evidence is missing.')
            for raw in feed['jobs']:
                if not isinstance(raw, dict) or raw.get('register') not in ('main', 'other') or raw.get('status', 'recommended') != 'recommended':
                    raise RuntimeError('Search findings need a valid register and recommendation status. Existing roles are unchanged.')
            with MUTEX, connect() as db:
                db.execute('UPDATE search_runs SET message=? WHERE id=?', ('Validating and loading the findings into both registers…', ident))
            # The importer validates the whole feed, resolves identities across BOTH
            # registers, and atomically preserves user stars, dispositions and dates.
            counts = import_feed(feed_path)
            added = counts['inserted']
            message = (f"Added {added} new {'position' if added == 1 else 'positions'}: "
                       f"{counts['addedMain']} main, {counts['addedOther']} Other Positions.") if added else 'Search complete. No worthwhile new positions to add.'
            if counts['updated']:
                message += f" Updated evidence for {counts['updated']} saved {'position' if counts['updated'] == 1 else 'positions'}."
            with MUTEX, connect() as db:
                db.execute("UPDATE search_runs SET status='complete',ended_at=?,message=?,counts=? WHERE id=?",
                           (now(), message, json.dumps(counts), ident))
    except Exception as error:
        logging.exception('JS on-demand search failed: %s', ident)
        with MUTEX, connect() as db:
            db.execute("UPDATE search_runs SET status='failed',ended_at=?,message=?,error=? WHERE id=?",
                       (now(), 'Search could not finish. Your saved register remains available.', str(error)[:2000], ident))
    finally:
        with MUTEX:
            RUNNING.discard(ident)


def claim_search(scheduled_on=None):
    if not migrate_settings()['completed']:
        raise Problem('Complete your search profile and upload a résumé first.', 409)
    initialize()
    with MUTEX, connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if scheduled_on:
            done = db.execute("SELECT id FROM search_runs WHERE scheduled_on=? AND status='complete' LIMIT 1", (scheduled_on,)).fetchone()
            if done:
                return done['id'], False
        active = db.execute("SELECT id FROM search_runs WHERE status IN ('queued','running')").fetchone()
        if active:
            if scheduled_on:
                raise Problem('Another search is in progress.', 409)
            return active['id'], False
        if db.execute("SELECT 1 FROM runs WHERE status IN ('queued','running')").fetchone() or db.execute(
                "SELECT 1 FROM preparations WHERE status IN ('queued','running')").fetchone():
            raise Problem('A career review or document is in progress. Start the search when it finishes.', 409)
        with generation_lock():
            pass
        ident = uuid.uuid4().hex
        db.execute('INSERT INTO search_runs(id,status,message,created_at,owner_pid,owner_token,scheduled_on) VALUES (?,?,?,?,?,?,?)',
                   (ident, 'queued', 'Queued to search both registers using your saved profile, stars and applications.', now(), PROCESS_ID, process_token(PROCESS_ID), scheduled_on))
        return ident, True


def start_search(data):
    if not isinstance(data, dict) or data:
        raise Problem('The search uses your saved profile and stars; no browser prompt or paths are accepted.')
    ident, launch = claim_search()
    if launch:
        with MUTEX:
            RUNNING.add(ident)
        try:
            threading.Thread(target=search_worker, args=(ident,), daemon=True, name='js-search-' + ident[:8]).start()
        except RuntimeError:
            with MUTEX, connect() as db:
                RUNNING.discard(ident)
                db.execute("UPDATE search_runs SET status='failed',ended_at=?,error=? WHERE id=?",
                           (now(), 'The search worker could not start. Restart the local service and retry.', ident))
    return state()


def state():
    refresh_seeds()
    with MUTEX, connect() as db:
        rows = db.execute('SELECT * FROM jobs ORDER BY json_extract(payload,\'$.recommendedOn\') DESC,created_at DESC,id').fetchall()
        for row in rows:
            discover_documents(db, row)
        meta = {row['key']: row['value'] for row in db.execute('SELECT * FROM metadata')}
        latest_search = db.execute('SELECT * FROM search_runs ORDER BY created_at DESC,rowid DESC LIMIT 1').fetchone()
        return dict(settings=public_settings(), profile=profile(), applicationWorkspace=application_workspace(), searchRun=public_search_run(latest_search), resilienceModel=resilience_model(), freshness=dict(checkedOn=meta.get('checkedOn', ''),
                    summary=meta.get('summary', 'No search has been completed yet.'), **schedule()),
                    jobs=[public_job(db, row) for row in rows])


def application_workspace():
    """Local, authored destination for a user-clicked application conversation."""
    try:
        config = json.loads((ROOT / 'integration' / 'application-workspace.json').read_text())
        ident = str(uuid.UUID(config['projectId']))
        return dict(projectId=ident, path=config.get('desktopPath', str(PROJECT)), serverWorkspace=config.get('serverWorkspace', ''))
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def posting_snapshot(ident):
    """Read a captured employer description. Never fetch URLs during a page request."""
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}', ident):
        raise Problem('Role not found.', 404)
    with connect() as db:
        job = json.loads(get_job(db, ident)['payload'])
    try:
        path = ROOT / 'data' / 'postings' / (ident + '.json')
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > 250_000:
            raise ValueError()
        saved = json.loads(path.read_text())
        if not isinstance(saved, dict):
            raise ValueError()
        url = external_url(saved.get('url', ''), 'posting source')
        if not url or canonical_url(url) != canonical_url(job['sourceUrl'] or job['applicationUrl']):
            raise ValueError()
        return dict(text=text(saved.get('text', ''), 'employer posting', 150_000),
                    capturedOn=checked_date(saved.get('capturedOn', ''), 'posting capture date'),
                    url=url, note=text(saved.get('note', ''), 'posting capture note', 2000))
    except (OSError, ValueError, TypeError, Problem):
        return dict(text='', note='Full employer text is not available in the saved record. Open the original posting for the complete description.')


def export_context():
    initialize()
    with MUTEX, connect() as db:
        jobs = []
        for row in db.execute('SELECT * FROM jobs ORDER BY created_at,id'):
            job = json.loads(row['payload'])
            star = db.execute('SELECT * FROM job_stars WHERE job_id=?', (row['id'],)).fetchone()
            jobs.append(dict(id=row['id'], employer=job['employer'], title=job['title'], requisition=job['requisition'],
                             sourceUrl=job['sourceUrl'], applicationUrl=job['applicationUrl'], status=row['status'],
                             appliedOn=row['applied_on'], revision=row['revision'], recommendedOn=job['recommendedOn'],
                             register=job.get('register', 'main'), explorationReason=job.get('explorationReason', ''),
                             starred=bool(star and star['starred']), starredAt=star['starred_at'] if star else None))
        events = [dict(row) for row in db.execute('SELECT * FROM status_events ORDER BY id')]
        feedback = search_feedback(db)
        meta = {row['key']: row['value'] for row in db.execute('SELECT * FROM metadata')}
        latest_search = db.execute('SELECT * FROM search_runs ORDER BY created_at DESC,rowid DESC LIMIT 1').fetchone()
        search_run = public_search_run(latest_search)
    return dict(format='job-hub-register-v1', exportedAt=now(), searchProfile=search_profile_context(), jobs=jobs, statusEvents=events,
                interestFeedback=feedback, freshness=dict(checkedOn=meta.get('checkedOn', ''), summary=meta.get('summary', '')),
                searchRun=search_run)


def feedback_description(job):
    return dict(description=job.get('summary', {}).get('description', ''),
                register=job.get('register', 'main'), explorationReason=job.get('explorationReason', ''),
                qualifications=job.get('summary', {}).get('qualifications', []),
                work=job.get('assessments', {}).get('work', ''),
                sector=job.get('company', {}).get('sector', ''), checkedOn=job.get('checkedOn', ''))


def search_feedback(db):
    starred = []
    for row in db.execute('SELECT jobs.*,job_stars.starred_at,job_stars.snapshot FROM jobs JOIN job_stars ON jobs.id=job_stars.job_id WHERE job_stars.starred=1 ORDER BY job_stars.starred_at DESC,jobs.id'):
        job = json.loads(row['payload'])
        starred.append(dict(id=row['id'], employer=job['employer'], title=job['title'], requisition=job['requisition'],
                            status=row['status'], starredAt=row['starred_at'], sourceUrl=job['sourceUrl'],
                            applicationUrl=job['applicationUrl'], current=feedback_description(job),
                            whenStarred=feedback_description(json.loads(row['snapshot']))))
    events = [dict(jobId=row['job_id'], starred=bool(row['starred']), at=row['at'])
              for row in db.execute('SELECT * FROM star_events ORDER BY id')]
    applied = []
    for row in db.execute("SELECT * FROM jobs WHERE status='applied' ORDER BY applied_on DESC,id"):
        job = json.loads(row['payload'])
        applied.append(dict(id=row['id'], employer=job['employer'], title=job['title'], sourceUrl=job['sourceUrl'], appliedOn=row['applied_on'], current=feedback_description(job)))
    return dict(format='job-hub-interest-v2', source='Current user stars and Applied actions', appliedJobs=applied, learningPolicy=search_profile_context()['learningPolicy'],
                meaning='A star expresses interest in this role and pins it within its register. Use actual duties and qualifications as positive search examples; inferred themes remain hypotheses. Unstarring removes this signal and is not a rejection.',
                starredJobs=starred, starEvents=events)


def export_register():
    """Atomic evidence export for research agents; the historic Markdown tracker is untouched."""
    with MUTEX:
        context = export_context()
        for name, value in (('applied-register.json', context), ('search-feedback.json', context['interestFeedback'])):
            path = DB_PATH.parent / name
            scratch = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                scratch.write_text(json.dumps(value, indent=2) + '\n')
                scratch.replace(path)
            finally:
                scratch.unlink(missing_ok=True)


def record_status_change(db, row, status, stamp, source):
    # Keep the original application date across archiving, restoration and undo.
    applied_on = row['applied_on'] or (today() if status == 'applied' else None)
    db.execute('UPDATE jobs SET status=?,applied_on=?,revision=revision+1,updated_at=? WHERE id=?',
               (status, applied_on, stamp, row['id']))
    db.execute('INSERT INTO status_events(job_id,old_status,new_status,at,source) VALUES (?,?,?,?,?)',
               (row['id'], row['status'], status, stamp, source))


def archive_old_jobs(day):
    """Archive active entries strictly older than six weeks as of a Chicago calendar day."""
    weeks = migrate_settings()['autoArchiveWeeks']
    if not weeks:
        return 0
    cutoff = date.fromisoformat(day) - timedelta(weeks=weeks)
    initialize()
    with MUTEX, connect() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('''SELECT id, status, applied_on, created_at,
                                    json_extract(payload, '$.recommendedOn') AS recommended_on
                             FROM jobs WHERE status IN ('recommended', 'applied')''').fetchall()
        stamp = now()
        archived = 0
        for row in rows:
            if row['recommended_on']:
                entered = date.fromisoformat(row['recommended_on'])
            else:
                # Older imports may only have the time the record was created.
                entered = datetime.fromisoformat(row['created_at']).astimezone(ZoneInfo(load_settings()['timezone'])).date()
            if entered < cutoff:
                record_status_change(db, row, 'dismissed', stamp, 'automatic six-week archive')
                archived += 1
    # Refresh the saved exports even on a retry after a committed batch.
    export_register()
    return archived


def change_status(data):
    if set(data) != {'id', 'status', 'revision'} or not isinstance(data.get('status'), str) or data['status'] not in STATUSES or type(data.get('revision')) is not int:
        raise Problem('Supply a job ID, valid status, and integer revision.')
    initialize()
    with MUTEX, connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = get_job(db, data['id'])
        if data['revision'] != row['revision']:
            raise Problem('This job changed in another tab or research refresh. Reload before saving.', 409)
        if data['status'] != row['status']:
            record_status_change(db, row, data['status'], now(), 'local JS job status control')
    export_register()
    return state()


def change_star(data):
    if set(data) != {'id', 'starred', 'revision'} or type(data.get('starred')) is not bool or type(data.get('revision')) is not int:
        raise Problem('Supply a job ID, a star selection and integer revision.')
    initialize()
    with MUTEX, connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = get_job(db, data['id'])
        if data['revision'] != row['revision']:
            raise Problem('This job changed in another window or research refresh. Reload before starring it.', 409)
        star = db.execute('SELECT * FROM job_stars WHERE job_id=?', (row['id'],)).fetchone()
        if bool(star and star['starred']) != data['starred']:
            stamp = now()
            db.execute('INSERT INTO job_stars VALUES (?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET starred=excluded.starred,starred_at=excluded.starred_at,snapshot=excluded.snapshot',
                       (row['id'], int(data['starred']), stamp if data['starred'] else None, row['payload']))
            db.execute('INSERT INTO star_events(job_id,starred,at,snapshot) VALUES (?,?,?,?)',
                       (row['id'], int(data['starred']), stamp, row['payload']))
            db.execute('UPDATE jobs SET revision=revision+1,updated_at=? WHERE id=?', (stamp, row['id']))
    export_register()
    return state()


@contextmanager
def generation_lock():
    """The child inherits this lock, preventing concurrent writers after a host crash."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with (DB_PATH.parent / 'generation.lock').open('a') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem('A document process is still active. Wait for it to stop before retrying.', 409)
        try:
            yield lock.fileno()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def run_search_agent(prompt, run_dir, lock_fd, *, search=True, weekly=False):
    provider = os.environ.get('JOB_SEARCH_PROVIDER', 'codex')
    if provider not in ('codex', 'claude'):
        raise RuntimeError('Set JOB_SEARCH_PROVIDER to codex or claude.')
    executable = (CODEX if provider == 'codex' and Path(CODEX).is_file() else shutil.which(provider))
    if not executable:
        raise RuntimeError(f'{provider.title()} CLI is unavailable. Install and sign in with your assistant, then retry Run search.')
    schema = search_schema()
    (run_dir / 'schema.json').write_text(json.dumps(schema))
    result_path = run_dir / 'result.json'
    if provider == 'codex':
        command = [str(executable), '--search', 'exec', '--ephemeral', '--skip-git-repo-check', '--sandbox', 'workspace-write',
                   '--disable', 'multi_agent', '--output-schema', str(run_dir / 'schema.json'), '--json',
                   '--output-last-message', str(result_path), '-C', str(PROJECT), '-']
    else:
        command = [str(executable), '-p', '--output-format', 'json', '--json-schema', json.dumps(schema), '--append-system-prompt', 'Search run result: ' + str(result_path)]
    # Keep existing authentication, model and approval settings. Never bypass permissions.
    with (run_dir / 'events.jsonl').open('w') as stdout, (run_dir / 'stderr.log').open('w') as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                   cwd=PROJECT, text=True, start_new_session=True, pass_fds=(lock_fd,))
        with MUTEX, connect() as db:
            db.execute('UPDATE search_runs SET runner_pid=? WHERE id=?', (process.pid, run_dir.name))
        try:
            timeout = 6600 if weekly else SEARCH_TIMEOUT
            process.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise RuntimeError(f'Search exceeded {timeout // 60} minutes and stopped. Retry to continue discovery.')
    if process.returncode:
        raise RuntimeError(f'{provider.title()} could not finish. Check the private run log, sign-in and required permissions, then retry.')
    if provider == 'claude':
        result = json.loads((run_dir / 'events.jsonl').read_text())
        if result.get('is_error') or not isinstance(result.get('structured_output'), dict):
            raise RuntimeError('Claude did not return a valid structured completion. Check permissions and the run log.')
        result_path.write_text(json.dumps(result['structured_output']))
    if not result_path.is_file():
        raise RuntimeError('The assistant finished without a completion result. Retry after reviewing the private run log.')
    try:
        return json.loads(result_path.read_text())
    except (ValueError, UnicodeError):
        raise RuntimeError('The assistant returned an invalid completion result.')


def handle(h, method):
    path = urlsplit(h.path).path
    if path != '/js' and not path.startswith(('/js/', '/api/js/')):
        return False
    if not h.trusted():
        h.reply({'error': 'Use the configured Job Hub address.'}, 403)
        return True
    try:
        if method == 'GET':
            assets = {
                '/js/profile.js': 'profile.js', '/js': 'index.html', '/js/': 'index.html', '/js/app.js': 'app.js', '/js/app.css': 'app.css',
                '/js/map-locations.js': 'map-locations.js', '/js/map-places.js': 'map-places.js',
                '/js/position-map-basemap.js': 'position-map-basemap.js',
                '/js/position-map-roads.js': 'position-map-roads.js',
                '/js/position-map-regional-roads.js': 'position-map-regional-roads.js',
                '/js/position-map.js': 'position-map.js', '/js/position-map.css': 'position-map.css',
            }
            if path in assets:
                file = ROOT / 'app' / assets[path]
                body = file.read_bytes()
                h.headers_out(200, mimetypes.guess_type(file.name)[0] or 'text/plain', len(body))
                h.wfile.write(body)
            elif path.startswith('/js/resumes/'):
                filename = path.removeprefix('/js/resumes/')
                record = next((item for item in migrate_settings()['resumeLinks'] if Path(item['path']).name == filename), None)
                if not record:
                    raise Problem('Résumé not found.', 404)
                h.headers_out(302, 'text/plain', 0, {'Location': '/api/js/resume/' + record['id']})
            elif path.startswith('/api/js/resume/'):
                file = saved_resume(path.removeprefix('/api/js/resume/'))
                body = file.read_bytes()
                h.headers_out(200, mimetypes.guess_type(file.name)[0] or 'application/octet-stream', len(body),
                              {'Content-Disposition': ('inline' if file.suffix.lower() == '.pdf' else 'attachment') + '; filename="resume' + file.suffix.lower() + '"'})
                h.wfile.write(body)
            elif path.startswith('/js/logos/'):
                file = logo_file(path.removeprefix('/js/logos/'))
                body = file.read_bytes()
                h.headers_out(200, mimetypes.guess_type(file.name)[0] or 'application/octet-stream', len(body))
                h.wfile.write(body)
            elif path == '/api/js/health':
                initialize()
                h.reply(dict(service='job-search', storage='Job Search', generation=os.environ.get('JOB_SEARCH_PROVIDER', 'codex')))
            elif path == '/api/js/state':
                h.reply(state())
            elif path == '/api/js/map-home':
                h.reply(dict(home=map_home()))
            elif path.startswith('/api/js/posting/'):
                h.reply(posting_snapshot(path.removeprefix('/api/js/posting/')))
            elif path.startswith('/api/js/preparation/'):
                raise Problem('Use Work on application to continue with your assistant.', 410)
            elif path.startswith('/api/js/file/'):
                ident = path.removeprefix('/api/js/file/')
                if not re.fullmatch(r'[a-f0-9]{32}', ident):
                    raise Problem('Document not found.', 404)
                # Serialize the readiness check AND byte snapshot with generation
                # queueing; existing artifact IDs point at mutable package files.
                with MUTEX, connect() as db:
                    row = db.execute('SELECT * FROM artifacts WHERE id=?', (ident,)).fetchone()
                    if row is None:
                        raise Problem('Document not found.', 404)
                    ensure_artifact_ready(db, row)
                    file = safe_artifact(row['path'])
                    body = file.read_bytes()
                headers = {'Content-Disposition': 'attachment; filename="' + file.name.replace('"', '') + '"'}
                h.headers_out(200, 'application/pdf' if file.suffix.lower() == '.pdf' else 'text/markdown; charset=utf-8', len(body), headers)
                h.wfile.write(body)
            else:
                raise Problem('Not found.', 404)
        elif method == 'POST':
            if h.headers.get('Origin') not in register_origins() or h.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                raise Problem('Use the local JS page to make changes.', 403)
            if h.headers.get('Transfer-Encoding'):
                raise Problem('Transfer encoding is not supported.', 400)
            try:
                length = int(h.headers.get('Content-Length', '0'))
            except ValueError:
                raise Problem('Invalid request length.')
            if not 0 < length <= (11_000_000 if path == '/api/js/profile' else 65536):
                raise Problem('Request is too large or empty.', 413)
            try:
                data = json.loads(h.rfile.read(length))
            except (ValueError, UnicodeError):
                raise Problem('Invalid JSON.')
            if not isinstance(data, dict):
                raise Problem('Invalid request.')
            if path == '/api/js/profile':
                result = save_settings(data)
            elif path == '/api/js/status':
                result = change_status(data)
            elif path == '/api/js/star':
                result = change_star(data)
            elif path == '/api/js/search':
                result = start_search(data)
            else:
                raise Problem('Not found.', 404)
            h.reply(result)
        else:
            raise Problem('Method not supported.', 405)
    except Problem as error:
        h.reply({'error': error.message}, error.status)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
        logging.exception('JS API request failed')
        h.reply({'error': 'The local job-search store is unavailable. Restore the Job Search workspace and retry.'}, 503)
    return True
