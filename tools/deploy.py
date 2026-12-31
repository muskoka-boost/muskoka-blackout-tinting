#!/usr/bin/env python3
"""Deploy this repo to cPanel over FTPS without overwriting the owner's edits.

The owner edits the live site with Boost CMS (/admin), which rewrites the HTML on the
server and stores photos in uploads/. We edit in GitHub. Every deploy therefore:

  1. PULLS owner edits (files changed on the server since our last deploy, plus new
     photos) into git. If both sides changed a text file it is 3-way merged; overlapping
     changes stop the deploy with nothing uploaded.
  2. UPLOADS only changed files (temp name + rename) and deletes files that we deployed
     earlier but that are gone from git.
  3. RECORDS what is live in admin/data/deploy-state.json (blocked from the web).

A server file we have no record of deploying is never replaced if it differs from git:
the deploy stops and lists it. --adopt takes the server's version into git instead.

Never uploaded, changed or deleted: config.php, admin/, and anything we did not deploy.

Environment: FTP_HOST, FTP_USER, FTP_PASSWORD (required), FTP_DIR (default public_html;
"." if the FTP account opens in the web root), FTP_PORT (21), FTP_TLS ("0" = plain FTP,
local testing only), DEPLOY_ROOT (tests).
"""
import argparse, ftplib, hashlib, io, json, os, posixpath, ssl, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(os.environ.get('DEPLOY_ROOT') or Path(__file__).resolve().parent.parent)
STATE = 'admin/data/deploy-state.json'
STATE_GUARD = 'admin/data/.htaccess'
OWNER_DIR = 'uploads/'
REPO_ONLY_DIRS = ('.github/', 'tools/')
REPO_ONLY = {'README.md', '.gitignore', '.gitattributes', '.nojekyll'}
SERVER_ONLY_DIRS = ('admin/', '.well-known/', 'cgi-bin/')
SERVER_ONLY = {'config.php'}
TEXT_EXT = {'.html', '.css', '.js', '.php', '.txt', '.xml', '.json', '.svg'}


def log(*a):
    print(*a, flush=True)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def git(*args, check=True):
    r = subprocess.run(['git', *args], cwd=ROOT, capture_output=True)
    if check and r.returncode:
        raise SystemExit(f'git {args[0]} failed:\n{r.stderr.decode(errors="replace")}')
    return r


def is_text(rel):
    return posixpath.basename(rel) == '.htaccess' or posixpath.splitext(rel)[1].lower() in TEXT_EXT


def same(rel, a, b):
    """Equal, ignoring Windows line endings in text files."""
    return a == b or (is_text(rel) and a.replace(b'\r\n', b'\n') == b.replace(b'\r\n', b'\n'))


def deployable(rel):
    return not (rel in REPO_ONLY or rel in SERVER_ONLY or rel.startswith(REPO_ONLY_DIRS + SERVER_ONLY_DIRS))


class Remote:
    def __init__(self):
        self.base = os.environ.get('FTP_DIR', 'public_html').strip().strip('/')
        if self.base == '.':
            self.base = ''
        tls = os.environ.get('FTP_TLS', '1') != '0'
        self.ftp = ftplib.FTP_TLS(context=ssl.create_default_context(), timeout=60) if tls else ftplib.FTP(timeout=60)
        self.ftp.encoding = 'utf-8'
        try:
            self.ftp.connect(os.environ['FTP_HOST'], int(os.environ.get('FTP_PORT', '21')))
            self.ftp.login(os.environ['FTP_USER'], os.environ['FTP_PASSWORD'])
        except ssl.SSLCertVerificationError as e:
            raise SystemExit(f'TLS certificate check failed ({e}). FTP_HOST must be the name on the certificate.')
        except ftplib.error_perm:
            raise SystemExit('FTP login refused - check the FTP_USER and FTP_PASSWORD secrets.')
        if tls:
            self.ftp.prot_p()
        self.home = self.ftp.pwd()
        self.made = set()

    def p(self, rel=''):
        return '/' + '/'.join(x for x in (self.home.strip('/'), self.base, rel) if x)

    def walk(self):
        """{path: [size, modified]} for every file (admin/data one level deep only)."""
        out = {}

        def rec(rel):
            for name, f in list(self.ftp.mlsd(self.p(rel), facts=['type', 'size', 'modify'])):
                if name in ('.', '..') or name.startswith('.deploy-tmp-'):
                    continue
                r = f'{rel}/{name}' if rel else name
                if f.get('type') == 'dir':
                    if r not in ('cgi-bin', '.well-known') and rel != 'admin/data':
                        rec(r)
                elif f.get('type') == 'file':
                    out[r] = [int(f.get('size', -1)), f.get('modify', '')]
        rec('')
        return out

    def get(self, rel):
        buf = io.BytesIO()
        self.ftp.retrbinary('RETR ' + self.p(rel), buf.write)
        return buf.getvalue()

    def put(self, rel, data):
        d = posixpath.dirname(rel)
        cur = ''
        for part in filter(None, d.split('/')):
            cur = posixpath.join(cur, part)
            if cur not in self.made:
                try:
                    self.ftp.mkd(self.p(cur))
                except ftplib.error_perm:
                    pass  # already exists
                self.made.add(cur)
        tmp = posixpath.join(d, '.deploy-tmp-' + posixpath.basename(rel))
        self.ftp.storbinary('STOR ' + self.p(tmp), io.BytesIO(data))
        try:
            self.ftp.sendcmd('SITE CHMOD 644 ' + self.p(tmp))
        except ftplib.all_errors:
            pass
        try:
            self.ftp.rename(self.p(tmp), self.p(rel))
        except ftplib.error_perm:  # some servers refuse to rename over an existing file
            self.ftp.delete(self.p(rel))
            self.ftp.rename(self.p(tmp), self.p(rel))


def merge(base, ours, theirs):
    """3-way merge; None on overlapping changes. Line endings are normalised first."""
    with tempfile.TemporaryDirectory() as t:
        names = []
        for name, data in (('ours', ours), ('base', base), ('theirs', theirs)):
            f = Path(t) / name
            f.write_bytes(data.replace(b'\r\n', b'\n'))
            names.append(str(f))
        r = subprocess.run(['git', 'merge-file', '-p', *names], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pull-only', action='store_true', help="only bring the owner's edits into git")
    ap.add_argument('--adopt', action='store_true', help='take the live version of files we have no record of deploying')
    ap.add_argument('--push', action='store_true', help='git push the sync commit before uploading')
    ap.add_argument('--dry-run', action='store_true', help='report only; change nothing')
    args = ap.parse_args()

    missing = [k for k in ('FTP_HOST', 'FTP_USER', 'FTP_PASSWORD') if not os.environ.get(k)]
    if missing:
        log(f'::error::Missing GitHub secret(s): {", ".join(missing)}. Nothing was deployed.')
        return 1
    if git('status', '--porcelain').stdout.strip():
        raise SystemExit('Uncommitted changes - commit them first.')

    rm = Remote()
    live = rm.walk()
    # Wrong folder (or an empty one)? Refuse rather than upload a second copy of the site.
    if 'index.html' not in live or STATE_GUARD not in live:
        log('::error::This folder does not look like the live site (no index.html or admin/data/.htaccess). '
            'Check the FTP_DIR variable: "." if the FTP account opens inside public_html.')
        return 1
    state = json.loads(rm.get(STATE))['files'] if STATE in live else {}
    tracked = {f for f in git('ls-files', '-z').stdout.decode().split('\0') if f and deployable(f)}
    log(f'connected: {len(live)} files on the server, {len(state)} recorded from earlier deploys')

    # ---- 1. pull ----
    pulled, conflicts, identical = {}, [], set()
    for rel, facts in sorted(live.items()):
        if not deployable(rel):
            continue
        entry, local = state.get(rel), (ROOT / rel).read_bytes() if rel in tracked else None
        if entry is None:
            if local is None:
                if rel.startswith(OWNER_DIR):
                    pulled[rel] = rm.get(rel)
                    identical.add(rel)
                    log('  new photo    ' + rel)
                continue
            remote = rm.get(rel)
            if same(rel, remote, local):
                identical.add(rel)
            elif args.adopt:
                pulled[rel] = remote
                identical.add(rel)
                log('  adopted      ' + rel)
            elif not args.pull_only:
                conflicts.append(f'{rel}: the live file differs from git and we have no record of deploying it')
            continue
        if facts == entry['remote']:
            continue
        remote = rm.get(rel)
        if local is not None and same(rel, remote, local):
            identical.add(rel)
            continue
        if sha(remote) == entry['sha']:
            continue
        if local is None:
            conflicts.append(f'{rel}: deleted in git but edited on the server')
        elif sha(local) == entry['sha']:
            pulled[rel] = remote
            identical.add(rel)
            log('  owner edit   ' + rel)
        elif args.pull_only:
            log(f'  skipped      {rel} (also changed in git; the next deploy will merge it)')
        else:
            base = git('show', f'{entry["commit"]}:{rel}', check=False).stdout
            merged = merge(base, local, remote) if is_text(rel) and sha(base) == entry['sha'] else None
            if merged is None:
                conflicts.append(f'{rel}: the owner and GitHub changed the same part')
            else:
                pulled[rel] = merged
                log('  merged       ' + rel)

    if conflicts:
        log('::error::Stopped before uploading anything. Sort these out by hand:')
        for c in conflicts:
            log('  CONFLICT ' + c)
        return 2

    if args.dry_run:
        contents = {r: pulled.get(r) or (ROOT / r).read_bytes() for r in tracked}
    else:
        for rel, data in pulled.items():
            if is_text(rel):
                data = data.replace(b'\r\n', b'\n')
            (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
            (ROOT / rel).write_bytes(data)
        if pulled:
            git('add', '--', *pulled)
        if git('diff', '--cached', '--name-only').stdout.strip():
            git('-c', 'user.name=github-actions[bot]', '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
                'commit', '-q', '-m', f'Sync website edits from the live site ({len(pulled)} files)')
            if args.push and git('push', '-q', 'origin', 'HEAD', check=False).returncode:
                raise SystemExit('git push failed (new commits on GitHub?). Nothing uploaded; run it again.')
        tracked |= set(pulled)
        contents = {r: (ROOT / r).read_bytes() for r in tracked}
    if args.pull_only:
        # Record what we pulled, so the owner's next edit is recognised as an edit too.
        if pulled and not args.dry_run:
            head = git('rev-parse', 'HEAD').stdout.decode().strip()
            for r in pulled:
                state[r] = {'sha': sha(contents[r]), 'commit': head, 'remote': live[r]}
            rm.put(STATE, json.dumps({'commit': head, 'files': state}, indent=1).encode())
        log(f'pull only: {len(pulled)} file(s) brought into git')
        return 0

    # ---- 2. upload ----
    def is_live(rel):
        if rel not in live:
            return False
        if rel in identical:  # git and the server already agree
            return True
        return rel in state and state[rel]['sha'] == sha(contents[rel]) and live[rel] == state[rel]['remote']

    uploads = sorted((r for r in tracked if not is_live(r)), key=lambda r: (r.endswith('.html'), r))
    gone = [r for r in state if r not in tracked and r in live and not r.startswith(OWNER_DIR)]
    log(f'upload {len(uploads)}, unchanged {len(tracked) - len(uploads)}, delete {len(gone)}')
    if args.dry_run:
        for r in uploads:
            log('  would upload ' + r)
        for r in gone:
            log('  would delete ' + r)
        return 0
    # The owner may have saved while we were working: check again right before uploading.
    now = rm.walk()
    if any(now.get(r) != live.get(r) for r in uploads + gone):
        log('::error::The live site changed during this deploy. Nothing uploaded; run it again.')
        return 3
    head = git('rev-parse', 'HEAD').stdout.decode().strip()
    for r in uploads:
        rm.put(r, contents[r])
        log('  uploaded ' + r)
    for r in gone:
        rm.ftp.delete(rm.p(r))
        log('  deleted ' + r)

    # ---- 3. record ----
    after = rm.walk()
    files = {}
    for r in tracked:
        # A file saved by the owner after our check keeps its old facts, so the next run pulls it.
        facts = after.get(r) if r in uploads or after.get(r) == live.get(r) else live.get(r)
        files[r] = {'sha': sha(contents[r]), 'commit': head, 'remote': facts}
    rm.put(STATE, json.dumps({'commit': head, 'deployed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                              'files': files}, indent=1).encode())
    rm.ftp.quit()
    log(f'done: {len(files)} files live at commit {head[:7]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
