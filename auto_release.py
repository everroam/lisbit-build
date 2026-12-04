"""Cloud coordinator: read-only source Git, build-repository state and tags only."""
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

BUILD = 'everroam/lisbit-build'
STATE_BRANCH = 'release-state'
FEED = 'https://dl.lisbit.app/desktop/'
TARGETS = ('darwin-arm64', 'darwin-amd64', 'windows-amd64', 'linux-amd64')
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-beta\.(0|[1-9][0-9]*))?')
UPDATE_PUBLIC_KEY = 'hBZK6SrGmV8GCpnpYMELtYkxYTY1NLqgfhfHwXH7L9o='


def version(value):
    match = VERSION.fullmatch(value)
    if not match: raise ValueError('Unsupported version.')
    return tuple(map(int, match.groups()[:3])) + ((0, int(match[4])) if match[4] else (1, 0))


def allocate(channel, versions):
    parsed = [version(v) for v in versions]
    latest = max(parsed)
    if channel == 'stable': return '.'.join(map(str, (*latest[:2], latest[2]+1)))
    if channel != 'beta' or any(v[3] == 1 for v in parsed):
        raise ValueError('Fixed feeds cannot safely return from stable to Beta.')
    return '.'.join(map(str, latest[:3]))+'-beta.'+str(latest[4]+1)


def product_change(files):
    for p in files:
        if p.endswith(('.md', '.rst', '_test.go')) or re.search(r'\.test\.[jt]sx?$', p): continue
        if p.startswith(('src/', 'internal/', 'resources/', 'locales/')) or p in ('main.go', 'mygo.config.ts', 'go.mod', 'go.sum', 'bun.lock'):
            return True
    return False


class Source:
    def __init__(self, root): self.root = root

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.DEVNULL).decode().strip()

    def head(self): return self.git('rev-parse', 'HEAD')

    def on_main(self, sha):
        if not re.fullmatch('[a-f0-9]{40}', sha): raise ValueError('Invalid source SHA.')
        self.git('merge-base', '--is-ancestor', sha, 'refs/remotes/origin/main')

    def package_version(self, sha): return json.loads(self.git('show', sha+':package.json'))['version']

    def deliveries(self, cursor, head):
        self.on_main(head)
        self.git('merge-base', '--is-ancestor', cursor, head)
        found = []
        for sha in reversed(self.git('rev-list', '--first-parent', cursor+'..'+head).splitlines()):
            message = self.git('show', '-s', '--format=%B', sha).splitlines()
            title = message[0]
            if title.startswith('Merge pull request '):
                title = next((line for line in message[1:] if line.strip()), title)
            if re.match(r'^(docs|chore|ci|build|test|style)(?:\([^)]*\))?!?:\s', title): continue
            if product_change(self.git('diff', '--name-only', sha+'^', sha).splitlines()):
                found.append({'sha': sha, 'title': title})
        return found


class GitHub:
    def __call__(self, route, data=None, method=None, missing=False):
        request = urllib.request.Request('https://api.github.com/repos/'+BUILD+'/'+route,
            data=json.dumps(data).encode() if data is not None else None,
            headers={'Authorization': 'Bearer '+os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'Lisbit-release/1.0'}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if missing and error.code == 404: return None
            raise ValueError('GitHub operation failed; inspect exact state before retrying mutations.') from None


def read(url, digest=False):
    request = urllib.request.Request(url, headers={'User-Agent': 'Lisbit-release/1.0', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(request, timeout=300) as response:
        if not digest: return json.load(response)
        h, size = hashlib.sha256(), 0
        for block in iter(lambda: response.read(1024*1024), b''):
            h.update(block); size += len(block)
        return {'sha256': h.hexdigest(), 'size': size}


def verify_signature(entry, download):
    if download['size'] != entry['size']: raise ValueError('Official signed archive size differs.')
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root/'key').write_bytes(bytes.fromhex('302a300506032b6570032100')+base64.b64decode(UPDATE_PUBLIC_KEY, validate=True))
        (root/'signature').write_bytes(base64.b64decode(entry['signature'], validate=True))
        (root/'digest').write_bytes(bytes.fromhex(download['sha256']))
        result = subprocess.run(['openssl', 'pkeyutl', '-verify', '-pubin', '-keyform', 'DER', '-inkey', str(root/'key'),
            '-rawin', '-in', str(root/'digest'), '-sigfile', str(root/'signature')], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode: raise ValueError('Official update signature differs.')


class Coordinator:
    def __init__(self, api, source, public_read=read): self.api, self.source, self.read = api, source, public_read

    def pages(self, route, key=None):
        result = []
        for page in range(1, 101):
            value = self.api(route+('&' if '?' in route else '?')+f'per_page=100&page={page}')
            rows = value[key] if key else value
            result.extend(rows)
            if len(rows) < 100: return result
        raise ValueError('Pagination limit; no truncated release decision.')

    def load(self, baseline):
        if not re.fullmatch('[a-f0-9]{40}', baseline): raise ValueError('Explicit activation baseline required.')
        ref = self.api('git/ref/heads/'+STATE_BRANCH, missing=True)
        self.exists = ref is not None
        self.head = ref['object']['sha'] if ref else self.api('git/ref/heads/main')['object']['sha']
        self.tree = self.api('git/commits/'+self.head)['tree']['sha']
        if not ref: return {'cursor': baseline, 'pending': None}
        value = self.api('contents/automatic.json?ref='+self.head)
        return json.loads(base64.b64decode(value['content']))

    def save(self, state):
        tree = self.api('git/trees', {'base_tree': self.tree, 'tree': [
            {'path': 'automatic.json', 'mode': '100644', 'type': 'blob', 'content': json.dumps(state, indent=2)+'\n'}]})
        commit = self.api('git/commits', {'message': 'Record automatic release state', 'tree': tree['sha'], 'parents': [self.head]})
        if self.exists:
            self.api('git/refs/heads/'+STATE_BRANCH, {'sha': commit['sha'], 'force': False}, method='PATCH')
        else:
            self.api('git/refs', {'ref': 'refs/heads/'+STATE_BRANCH, 'sha': commit['sha']})
        self.head, self.tree, self.exists = commit['sha'], tree['sha'], True
        return self.head

    def inspect(self, baseline):
        state = self.load(baseline)
        sha = self.source.head()
        return sha if not state['pending'] and self.source.deliveries(state['cursor'], sha) else ''

    def acceptance(self, pending):
        run = self.api('actions/runs/'+str(pending['acceptance_run']))
        beta_wake = (run['event'] == 'workflow_dispatch' and pending['mode'] == 'beta'
                     and run.get('display_title') == 'Wake Beta '+pending['sha'])
        if run['head_branch'] != 'main' or (run['event'] != 'schedule' and not beta_wake) or run['path'] != '.github/workflows/automatic.yml':
            raise ValueError('Unexpected acceptance run.')
        jobs = self.pages(f"actions/runs/{run['id']}/jobs", 'jobs')
        if not any(j['name'] == 'Cloud acceptance ('+pending['sha']+')' and j['conclusion'] == 'success' for j in jobs):
            raise ValueError('Exact source did not pass cloud acceptance.')

    def preflight(self, baseline, channel, tag, sha, tools=''):
        state = self.load(baseline)
        p = state['pending']
        if tools or channel not in ('beta', 'stable') or not p or (p['mode'], p['tag'], p['sha']) != (channel, tag, sha):
            raise ValueError('Dispatch differs from prepared release.')
        parsed = version(tag.removeprefix('v'))
        if not tag.startswith('v') or (parsed[3] == 0) != (channel == 'beta'): raise ValueError('Channel/tag differs.')
        if self.source.head() != sha: raise ValueError('Checkout SHA differs.')
        self.source.on_main(sha)
        self.acceptance(p)
        ref = self.api('git/ref/tags/'+tag)
        if ref['object']['type'] != 'commit' or ref['object']['sha'] != p['tag_target']:
            raise ValueError('Reserved tag differs.')
        if self.api('releases/tags/'+tag, missing=True): raise ValueError('Release already exists.')
        for target in TARGETS:
            live = self.read(FEED+'update-'+target+'.json')['version']
            if parsed <= version(live) or channel == 'beta' and version(live)[3] == 1: raise ValueError('Not a new channel version.')
        return p

    def verify_publication(self, pending):
        tag = pending['tag']; v = tag[1:]
        release = self.api('releases/tags/'+tag)
        if release['draft'] or release['prerelease'] != ('-beta.' in tag): raise ValueError('Unexpected mirror channel.')
        expected = {f'lisbit-{v}-arm64.dmg', f'lisbit-{v}-amd64.dmg', f'lisbit-setup-{v}-amd64.exe',
                    f"lisbit_{v.replace('-beta.', '~beta.')}_amd64.deb", f'lisbit-{v}-linux-amd64.tar.gz'}
        # GitHub normalizes the Debian prerelease separator to a dot on upload.
        official = {name.replace('~', '.'): name for name in expected}
        assets = self.pages(f"releases/{release['id']}/assets")
        if len(assets) != 5 or {a['name'] for a in assets} != official.keys(): raise ValueError('Incomplete mirror.')
        for a in assets:
            download = self.read(FEED+official[a['name']], True)
            if a['state'] != 'uploaded' or a['size'] < 1 or a['size'] != download['size'] or a.get('digest') != 'sha256:'+download['sha256']:
                raise ValueError('Mirror and official bytes differ.')
        for target in TARGETS:
            manifest = self.read(FEED+'update-'+target+'.json')
            if manifest['version'] != v: raise ValueError('Feed has not fully advanced.')
            for entry in (manifest, *manifest.get('deltas', [])):
                url = entry['url']
                if not url.startswith(FEED) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]+', url[len(FEED):]): raise ValueError('Unexpected update URL.')
                verify_signature(entry, self.read(url, True))
        return {'version': v, 'source_sha': pending['sha'], 'run': pending['run_url'],
                'downloads': 'https://lisbit.app', 'mirror': release['html_url'], 'verified': True}

    def reconcile(self, state):
        p = state['pending']
        if not p.get('tag_target'):
            p['tag_target'] = self.head
            self.save(state)
        tag, sha = p['tag'], p['sha']
        ref = self.api('git/ref/tags/'+tag, missing=True)
        if ref is None: self.api('git/refs', {'ref': 'refs/tags/'+tag, 'sha': p['tag_target']})
        elif ref['object']['sha'] != p['tag_target'] or ref['object']['type'] != 'commit': raise ValueError('Never move an existing tag.')
        title = p['mode']+' '+tag+' '+sha
        runs = ([self.api('actions/runs/'+str(p['run_id']))] if p.get('run_id') else
                [r for r in self.pages('actions/workflows/release.yml/runs?event=workflow_dispatch&branch=main', 'workflow_runs') if r['display_title'] == title])
        if len(runs) > 1: raise ValueError('Ambiguous dispatch; do not retry.')
        if not runs:
            if p.get('dispatch_reserved'): raise ValueError('Unknown dispatch outcome; inspect before recovery.')
            p['dispatch_reserved'] = True; self.save(state)
            run = self.api('actions/workflows/release.yml/dispatches', {'ref': 'main', 'inputs': {'mode': p['mode'], 'tag': tag, 'source_sha': sha}})
            p.update(run_id=run['workflow_run_id'], run_url=run['html_url']); self.save(state)
            return 'Release dispatched; publication is not yet verified.'
        run = runs[0]
        if run['display_title'] != title or run['head_branch'] != 'main' or run['event'] != 'workflow_dispatch': raise ValueError('Run identity differs.')
        p.update(run_id=run['id'], run_url=run['html_url'])
        if run['status'] != 'completed': return 'Release in progress.'
        jobs = self.pages(f"actions/runs/{run['id']}/jobs", 'jobs')
        if run['conclusion'] != 'success' or not {'Publish', 'Build (macos)', 'Build (linux)', 'Build (windows)'}.issubset({j['name'] for j in jobs if j['conclusion'] == 'success'}):
            raise ValueError('Failed or skipped publication; pending state retained.')
        report = self.verify_publication(p)
        state.update(cursor=sha, pending=None, last_report=report); self.save(state)
        return 'Verified '+report['version']+' — '+report['downloads']+' — '+report['mirror']

    def tick(self, channel, baseline, accepted_sha, acceptance_run, wake_sha=''):
        if channel not in ('beta', 'stable'): raise ValueError('Explicit channel required.')
        state = self.load(baseline)
        if wake_sha:
            p = state['pending']
            if (channel != 'beta' or not re.fullmatch('[a-f0-9]{40}', wake_sha)
                    or wake_sha != self.source.head() or p and (p['sha'], p['mode']) != (wake_sha, channel)):
                raise ValueError('Beta wake does not match source or pending release.')
        if state['pending']: return self.reconcile(state)
        sha = self.source.head()
        deliveries = self.source.deliveries(state['cursor'], sha)
        if not deliveries: return 'No new user-facing delivery.'
        if accepted_sha != sha: raise ValueError('Exact main source was not accepted.')
        p = {'sha': sha, 'mode': channel, 'acceptance_run': int(acceptance_run)}
        self.acceptance(p)
        versions = [self.source.package_version(sha)]+[self.read(FEED+'update-'+t+'.json')['version'] for t in TARGETS]
        versions += [t['name'][1:] for t in self.pages('tags') if t['name'].startswith('v') and VERSION.fullmatch(t['name'][1:])]
        v = allocate(channel, versions)
        p.update(tag='v'+v, notes=f'## [{v}] - {datetime.date.today().isoformat()}\n\n### Changed\n'+
            '\n'.join('- '+d['title'].replace('\r', ' ').replace('\n', ' ')+f" ({d['sha'][:7]})" for d in deliveries)+'\n')
        state['pending'] = p; self.save(state)
        return self.reconcile(state)


def main():
    try:
        c = Coordinator(GitHub(), Source(os.environ['SOURCE_DIRECTORY']))
        baseline, channel = os.environ['AUTO_RELEASE_START_SHA'], os.environ['APP_RELEASE_CHANNEL']
        action = os.environ.get('COORDINATOR_ACTION', 'tick')
        if action == 'inspect':
            sha = c.inspect(baseline)
            with open(os.environ['GITHUB_OUTPUT'], 'a') as out: out.write('source_sha='+sha+'\n')
            print('Read-only source inspection passed; no publication attempted.')
            return 0
        if action == 'preflight':
            if os.environ['APP_MODE'] != channel: raise ValueError('Wrong channel.')
            p = c.preflight(baseline, channel, os.environ['APP_TAG'], os.environ['APP_SHA'], os.environ.get('TOOLS_RUN_ID', ''))
            with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
                out.write('source_sha='+p['sha']+'\nrelease_version='+p['tag'][1:]+'\n')
                out.write('release_notes='+base64.b64encode(p['notes'].encode()).decode()+'\nupdate_public_key='+UPDATE_PUBLIC_KEY+'\n')
            print('Application preflight passed.'); return 0
        if action != 'tick': raise ValueError('Unsupported action.')
        message = c.tick(channel, baseline, os.environ.get('ACCEPTED_SOURCE_SHA', ''), os.environ['GITHUB_RUN_ID'], os.environ.get('WAKE_BETA_SHA', ''))
        print(message)
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary: summary.write('## Automatic application release\n\n'+message+'\n')
        return 0
    except Exception:
        print('Automatic release blocked or failed; no publication success reported. Inspect exact workflow and release-state branch.')
        return 1


if __name__ == '__main__': raise SystemExit(main())
