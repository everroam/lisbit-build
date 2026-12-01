"""Trusted cloud coordinator. No application code is executed; diagnostics stay private."""
import base64
import datetime
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
import urllib.error
import urllib.request

SOURCE = 'everroam/lisbit'
BUILD = 'everroam/lisbit-build'
STATE = '.release/automatic.json'
FEED = 'https://dl.lisbit.app/desktop/'
TARGETS = ('darwin-arm64', 'darwin-amd64', 'windows-amd64', 'linux-amd64')
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-beta\.(0|[1-9][0-9]*))?')
UPDATE_PUBLIC_KEY = 'hBZK6SrGmV8GCpnpYMELtYkxYTY1NLqgfhfHwXH7L9o='


def version(value):
    match = VERSION.fullmatch(value)
    if not match:
        raise ValueError('Unsupported version.')
    return tuple(map(int, match.groups()[:3])) + ((0, int(match[4])) if match[4] else (1, 0))


def allocate(channel, versions):
    parsed = [version(v) for v in versions]
    latest = max(parsed)
    if channel == 'stable':
        return '.'.join(map(str, (*latest[:2], latest[2]+1)))
    if channel != 'beta' or any(v[3] == 1 for v in parsed):
        raise ValueError('Fixed feeds cannot safely return from stable to Beta.')
    return '.'.join(map(str, latest[:3]))+'-beta.'+str(latest[4]+1)


def product_change(files):
    for p in files:
        if p.endswith(('.md', '.rst', '_test.go')) or re.search(r'\.test\.[jt]sx?$', p):
            continue
        if p.startswith(('src/', 'internal/', 'resources/', 'locales/')) or p in ('main.go', 'mygo.config.ts', 'go.mod', 'go.sum', 'bun.lock'):
            return True
    return False


class GitHub:
    def __call__(self, repo, route, data=None, method=None, missing=False):
        token = os.environ['SOURCE_AUTOMATION_TOKEN'] if repo == SOURCE else os.environ['GH_TOKEN']
        request = urllib.request.Request('https://api.github.com/repos/'+repo+'/'+route,
            data=json.dumps(data).encode() if data is not None else None,
            headers={'Authorization': 'Bearer '+token, 'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'Lisbit-release/1.0'},
            method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if missing and error.code == 404:
                return None
            raise ValueError('GitHub operation failed; inspect private state before retrying mutations.') from None


def read(url, digest=False):
    request = urllib.request.Request(url, headers={'User-Agent': 'Lisbit-release/1.0', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(request, timeout=300) as response:
        if not digest:
            return json.load(response)
        h, size = hashlib.sha256(), 0
        for block in iter(lambda: response.read(1024*1024), b''):
            h.update(block)
            size += len(block)
        return {'sha256': h.hexdigest(), 'size': size}


def verify_signature(entry, download):
    if download['size'] != entry['size']:
        raise ValueError('Official signed archive size differs.')
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root/'key').write_bytes(bytes.fromhex('302a300506032b6570032100')+base64.b64decode(UPDATE_PUBLIC_KEY, validate=True))
        (root/'signature').write_bytes(base64.b64decode(entry['signature'], validate=True))
        (root/'digest').write_bytes(bytes.fromhex(download['sha256']))
        result = subprocess.run(['openssl', 'pkeyutl', '-verify', '-pubin', '-keyform', 'DER', '-inkey', str(root/'key'),
            '-rawin', '-in', str(root/'digest'), '-sigfile', str(root/'signature')], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError('Official update signature differs.')


class Coordinator:
    def __init__(self, api, public_read=read):
        self.api, self.read = api, public_read

    def pages(self, repo, route, key=None):
        result = []
        for page in range(1, 101):
            value = self.api(repo, route+('&' if '?' in route else '?')+f'per_page=100&page={page}')
            rows = value[key] if key else value
            result.extend(rows)
            if len(rows) < 100:
                return result
        raise ValueError('Pagination limit; no truncated release decision.')

    def file(self, path, sha):
        value = self.api(SOURCE, 'contents/'+path+'?ref='+sha, missing=True)
        return base64.b64decode(value['content']).decode() if value else None

    def save(self, state, files=None):
        # The parent and base tree are the snapshot we inspected, not a new main.
        # A concurrent main update makes the non-force ref update fail closed.
        contents = {STATE: json.dumps(state, indent=2)+'\n', **(files or {})}
        tree = self.api(SOURCE, 'git/trees', {'base_tree': self.tree, 'tree': [
            {'path': p, 'mode': '100644', 'type': 'blob', 'content': c} for p, c in contents.items()]})
        commit = self.api(SOURCE, 'git/commits', {'message': 'chore(release): automatic release state [skip ci]',
            'tree': tree['sha'], 'parents': [self.head]})
        self.api(SOURCE, 'git/refs/heads/main', {'sha': commit['sha'], 'force': False}, method='PATCH')
        self.head, self.tree = commit['sha'], tree['sha']
        return self.head

    def accepted(self, sha, check_name, actor_id):
        statuses = self.pages(SOURCE, 'commits/'+sha+'/statuses')
        latest = next((s for s in statuses if s['context'] == check_name and str(s['creator']['id']) == actor_id), None)
        return latest is not None and latest['state'] == 'success'

    def inspect(self, baseline):
        if not re.fullmatch('[a-f0-9]{40}', baseline):
            raise ValueError('An explicit activation baseline is required.')
        self.head = self.api(SOURCE, 'git/ref/heads/main')['object']['sha']
        raw = self.file(STATE, self.head)
        state = json.loads(raw) if raw else {'cursor': baseline, 'pending': None}
        return self.head if not state['pending'] and self.deliveries(state['cursor']) else ''

    def attest(self, sha, result, context, actor_id):
        if not re.fullmatch('[a-f0-9]{40}', sha) or not context or not actor_id.isdecimal():
            raise ValueError('Invalid acceptance identity.')
        status = self.api(SOURCE, 'statuses/'+sha, {'context': context,
            'state': 'success' if result == 'success' else 'pending' if result == 'pending' else 'failure',
            'description': 'Cloud acceptance '+result})
        if str(status['creator']['id']) != actor_id:
            raise ValueError('Acceptance credential does not belong to the configured actor.')

    def deliveries(self, cursor):
        comparison = self.api(SOURCE, 'compare/'+cursor+'...'+self.head)
        if comparison['status'] not in ('ahead', 'identical') or comparison['total_commits'] > 250:
            raise ValueError('Baseline is not an ancestor or comparison is truncated.')
        commits = comparison['commits']
        if len(commits) != comparison['total_commits']:
            raise ValueError('Incomplete history.')
        history = {c['sha'] for c in commits}
        found = {}
        for commit in commits:
            for pr in self.pages(SOURCE, 'commits/'+commit['sha']+'/pulls'):
                if not pr.get('merged_at') or pr['base']['ref'] != 'main' or pr['base']['repo']['full_name'] != SOURCE:
                    continue
                if pr['merge_commit_sha'] not in history:
                    continue
                if re.match(r'^(docs|chore|ci|build|test|style)(?:\([^)]*\))?!?:\s', pr['title']):
                    continue
                files = self.pages(SOURCE, f"pulls/{pr['number']}/files")
                if len(files) >= 3000:
                    raise ValueError('Truncated PR files.')
                if product_change([f['filename'] for f in files]):
                    found[pr['number']] = pr
        return sorted(found.values(), key=lambda p: (p['merged_at'], p['number']))

    def verify_publication(self, pending):
        tag = pending['tag']
        release = self.api(BUILD, 'releases/tags/'+tag)
        if release['draft'] or release['prerelease'] != ('-beta.' in tag):
            raise ValueError('Unexpected mirror channel.')
        v = tag[1:]
        deb = v.replace('-beta.', '~beta.')
        expected = {f'lisbit-{v}-arm64.dmg', f'lisbit-{v}-amd64.dmg',
                    f'lisbit-setup-{v}-amd64.exe', f'lisbit_{deb}_amd64.deb', f'lisbit-{v}-linux-amd64.tar.gz'}
        assets = self.pages(BUILD, f"releases/{release['id']}/assets")
        if len(assets) != 5 or {a['name'] for a in assets} != expected:
            raise ValueError('Incomplete mirror.')
        for a in assets:
            download = self.read(FEED+a['name'], True)
            if a['state'] != 'uploaded' or a['size'] < 1 or a['size'] != download['size'] or a.get('digest') != 'sha256:'+download['sha256']:
                raise ValueError('Mirror and official bytes differ.')
        for target in TARGETS:
            manifest = self.read(FEED+'update-'+target+'.json')
            if manifest['version'] != v or not manifest.get('signature') or manifest['size'] < 1:
                raise ValueError('Feed has not fully advanced.')
            for entry in (manifest, *manifest.get('deltas', [])):
                url = entry['url']
                if not url.startswith(FEED) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]+', url[len(FEED):]):
                    raise ValueError('Unexpected official update URL.')
                verify_signature(entry, self.read(url, True))
        return {'version': v, 'source_sha': pending['sha'], 'run': pending['run_url'],
                'downloads': 'https://lisbit.app', 'mirror': release['html_url'], 'verified': True}

    def reconcile(self, state):
        pending = state['pending']
        if not pending.get('sha'):
            # Recover a crash after the atomic version+state commit, before its
            # SHA was recorded. Later state writes never change package/changelog.
            changes = self.api(SOURCE, 'commits?path='+STATE+'&sha='+self.head+'&per_page=1')
            pending['sha'] = changes[0]['sha']
            self.save(state)
        sha, tag = pending['sha'], pending['tag']
        ref = self.api(SOURCE, 'git/ref/tags/'+tag, missing=True)
        if ref is None:
            self.api(SOURCE, 'git/refs', {'ref': 'refs/tags/'+tag, 'sha': sha})
        elif ref['object']['sha'] != sha or ref['object']['type'] != 'commit':
            raise ValueError('Never move or replace an existing release tag.')
        title = pending['mode']+' '+tag+' '+sha
        runs = ([self.api(BUILD, 'actions/runs/'+str(pending['run_id']))] if pending.get('run_id') else
                [r for r in self.pages(BUILD, 'actions/workflows/release.yml/runs?event=workflow_dispatch&branch=app-release', 'workflow_runs')
                 if r['display_title'] == title])
        if len(runs) > 1:
            raise ValueError('Ambiguous dispatch; do not retry.')
        if not runs:
            if pending.get('dispatch_reserved'):
                # GitHub dispatch has no idempotency key. Unknown outcome must
                # never become another dispatch, even after a process crash.
                raise ValueError('Reserved dispatch missing; inspect exact tag/SHA run before recovery.')
            pending['dispatch_reserved'] = True
            self.save(state)
            run = self.api(BUILD, 'actions/workflows/release.yml/dispatches', {
                'ref': 'app-release', 'inputs': {'mode': pending['mode'], 'tag': tag, 'source_sha': sha},
                'return_run_details': True})
            pending.update(run_id=run['workflow_run_id'], run_url=run['html_url'])
            self.save(state)
            return 'Release dispatched; publication is not yet verified.'
        run = runs[0]
        if pending.get('run_id', run['id']) != run['id'] or run['display_title'] != title or run['head_branch'] != 'app-release' or run['event'] != 'workflow_dispatch':
            raise ValueError('Run identity differs.')
        pending.update(run_id=run['id'], run_url=run['html_url'])
        if run['status'] != 'completed':
            return 'Release in progress.'
        jobs = self.pages(BUILD, f"actions/runs/{run['id']}/jobs", 'jobs')
        required = {'Publish', 'Build (macos)', 'Build (linux)', 'Build (windows)'}
        if run['conclusion'] != 'success' or not required.issubset({j['name'] for j in jobs if j['conclusion'] == 'success'}):
            raise ValueError('Release failed or skipped publication; pending state retained, not published.')
        report = self.verify_publication(pending)
        state.update(cursor=pending['base'], pending=None, last_report=report)
        self.save(state)
        return 'Verified '+report['version']+' — '+report['downloads']+' — '+report['mirror']

    def tick(self, channel, baseline, check_name, actor_id):
        if channel not in ('beta', 'stable') or not re.fullmatch('[a-f0-9]{40}', baseline) or not check_name or not actor_id.isdecimal():
            raise ValueError('Explicit channel, activation baseline and trusted acceptance check are required.')
        self.head = self.api(SOURCE, 'git/ref/heads/main')['object']['sha']
        self.tree = self.api(SOURCE, 'git/commits/'+self.head)['tree']['sha']
        raw = self.file(STATE, self.head)
        state = json.loads(raw) if raw else {'cursor': baseline, 'pending': None}
        if state['pending']:
            return self.reconcile(state)
        prs = self.deliveries(state['cursor'])
        if not prs:
            return 'No new user-facing delivery.'
        # The acceptance belongs to this exact main tree, including other merges
        # or direct commits. An older green PR check is not enough.
        if not self.accepted(self.head, check_name, actor_id):
            return 'Waiting for successful acceptance of exact main SHA.'
        package = json.loads(self.file('package.json', self.head))
        versions = [package['version']]+[self.read(FEED+'update-'+t+'.json')['version'] for t in TARGETS]
        for repo in (SOURCE, BUILD):
            versions.extend(t['name'][1:] for t in self.pages(repo, 'tags') if t['name'].startswith('v') and VERSION.fullmatch(t['name'][1:]))
        v = allocate(channel, versions)
        notes = '\n'.join('- '+re.sub(r'[\r\n]', ' ', p['title'])+f" (#{p['number']})" for p in prs)
        changelog = self.file('CHANGELOG.md', self.head)
        section = f'## [{v}] - {datetime.date.today().isoformat()}\n\n### Changed\n{notes}\n\n'
        headings = re.search(r'^## ', changelog, re.M)
        offset = headings.start() if headings else len(changelog)
        package['version'] = v
        state['pending'] = {'tag': 'v'+v, 'mode': 'beta' if channel == 'beta' else 'stable',
                            'base': self.head, 'deliveries': [p['number'] for p in prs]}
        state['pending']['sha'] = self.save(state, {'package.json': json.dumps(package, indent=2)+'\n',
            'CHANGELOG.md': changelog[:offset]+section+changelog[offset:]})
        self.save(state)
        return self.reconcile(state)


def main():
    try:
        coordinator = Coordinator(GitHub())
        context, actor = os.environ['AUTO_ACCEPTANCE_CHECK'], os.environ['AUTO_ACCEPTANCE_ACTOR_ID']
        action = os.environ.get('COORDINATOR_ACTION', 'tick')
        if action == 'inspect':
            sha = coordinator.inspect(os.environ['AUTO_RELEASE_START_SHA'])
            if sha:
                coordinator.attest(sha, 'pending', context, actor)
                with open(os.environ['GITHUB_OUTPUT'], 'a') as out: out.write('source_sha='+sha+'\n')
            return 0
        if action == 'attest':
            result = os.environ['ACCEPTANCE_RESULT']
            coordinator.attest(os.environ['ACCEPTANCE_SHA'], result, context, actor)
            return 0 if result == 'success' else 1
        if action != 'tick': raise ValueError('Unsupported action.')
        message = coordinator.tick(os.environ['APP_RELEASE_CHANNEL'], os.environ['AUTO_RELEASE_START_SHA'], context, actor)
        print(message)
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write('## Automatic application release\n\n'+message+'\n')
        return 0
    except Exception:
        # Neither source API replies, private titles, URLs with credentials nor
        # exception text enter the public workflow's console/summary.
        print('Automatic release blocked or failed; no publication success reported. Inspect private release state and exact workflow run.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
