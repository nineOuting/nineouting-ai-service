"""Copy actual ELF dependencies and retain their Debian package records.
Interactive terminal extensions are intentionally excluded from this server runtime.
SQLite is independently built, hash verified and recorded in runtime-sources.json.
"""
import json,os,pathlib,re,shutil,subprocess
root=pathlib.Path('/runtime');root.mkdir()
skip=('_curses','readline.','_uuid.','_tkinter.','nis.')
for p in pathlib.Path('/usr/local/lib/python3.12/lib-dynload').glob('*.so'):
 if p.name.startswith(skip):p.unlink()
libs=set()
for base in [pathlib.Path('/usr/local')]:
 for p in base.rglob('*'):
  if not p.is_file() or p.is_symlink():continue
  with p.open('rb') as f:magic=f.read(4)
  if magic!=b'\x7fELF':continue
  s=subprocess.run(['ldd',str(p)],capture_output=True,text=True,env={**os.environ,'LD_LIBRARY_PATH':'/usr/local/lib:/usr/local/lib/python3.12/site-packages/torch/lib'})
  missing=[l for l in s.stdout.splitlines() if 'not found' in l]
  if missing:raise RuntimeError(f'{p}: {missing}')
  for line in s.stdout.splitlines():
   m=re.search(r'(?:=>\s*)?(/[^\s]+)',line)
   if m and not m[1].startswith('/usr/local/'):libs.add(m[1])
packages=set();manifest=[]
for name in sorted(libs):
 p=pathlib.Path(name);dest=root/name.lstrip('/');dest.parent.mkdir(parents=True,exist_ok=True)
 shutil.copyfile(p,dest);os.chmod(dest,p.stat().st_mode)
 q=subprocess.run(['dpkg-query','-S',str(p.resolve())],capture_output=True,text=True)
 if q.returncode:q=subprocess.run(['dpkg-query','-S',name],capture_output=True,text=True)
 if q.returncode:raise RuntimeError('No package owner: '+name)
 pkg=q.stdout.split(': ')[0].splitlines()[0];packages.add(pkg)
 manifest.append({'path':name,'package':pkg})
records=pathlib.Path('/var/lib/dpkg/status').read_text().split('\n\n')
statusdir=root/'var/lib/dpkg/status.d';statusdir.mkdir(parents=True)
for pkg in sorted(packages):
 name=pkg.split(':')[0]
 rec=next(r for r in records if r.startswith('Package: '+name+'\n'))
 (statusdir/name).write_text(rec+'\n')
for name in ['etc/ssl/openssl.cnf']:
 p=pathlib.Path('/'+name)
 if p.exists():dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest)
share=root/'usr/share/runtime';share.mkdir(parents=True)
(share/'debian-libraries.json').write_text(json.dumps(manifest,indent=2))
(share/'sources.json').write_text(json.dumps({'sqlite':{'version':'3.54.1','url':'https://www.sqlite.org/2026/sqlite-autoconf-3540100.tar.gz','sha3_256':'b6ced585c750916b1052667239a12c25a7ff34e7f06e1e6e01ecb0427657d9c4'},'excluded_optional_stdlib_extensions':['curses','readline','tkinter (absent native dependencies in original slim image)','native _uuid (uuid.py fallback retained)','nis (deprecated NIS client not used by services)']},indent=2))
print('Runtime libraries:',len(libs),'Debian packages:',sorted(packages))

for name in ['etc/os-release','etc/nsswitch.conf','etc/ssl/certs','usr/share/zoneinfo']:
 p=pathlib.Path('/'+name);dest=root/name
 dest.parent.mkdir(parents=True,exist_ok=True)
 if p.is_dir():shutil.copytree(p,dest,dirs_exist_ok=True,symlinks=False)
 elif p.exists():shutil.copyfile(p,dest)
(root/'etc/passwd').write_text('root:x:0:0:root:/root:/sbin/nologin\napp:x:10001:10001:app:/tmp:/sbin/nologin\n')
(root/'etc/group').write_text('root:x:0:\napp:x:10001:\n')
for pkg in packages:
 p=pathlib.Path('/usr/share/doc')/pkg.split(':')[0]/'copyright'
 if p.exists():dest=root/str(p).lstrip('/');dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,dest)

(root/'var/lib/dpkg/status').write_text('\n'.join(p.read_text() for p in sorted(statusdir.glob('*'))))
for name in ['etc/lsb-release','etc/debian_version','usr/lib/os-release']:
 p=pathlib.Path('/'+name)
 if p.exists():dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,dest)
(root/'tmp').mkdir(mode=0o1777,exist_ok=True)
os.chmod(root/'tmp',0o1777)
