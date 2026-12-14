from pathlib import Path
import os,subprocess,tempfile,unittest
ROOT=Path(__file__).resolve().parents[2]
NAMES=['current']
class ReleaseGuard(unittest.TestCase):
 def test_missing_verified_release_fails_without_creating_release(self):
  for name in NAMES:
   with self.subTest(service=name),tempfile.TemporaryDirectory() as td:
    d=Path(td)
    git=d/'git';git.write_text('''#!/bin/bash
case "$1" in
fetch) exit 0;;
tag) if [[ "$2" == -l && "$3" == "v*" ]]; then echo v1.0.0; fi;;
rev-parse) printf '%040d\\n' 1;;
esac
''');git.chmod(0o755)
    gh=d/'gh';gh.write_text('#!/bin/bash\necho CALLED >> "$CALLS"\nexit 99\n');gh.chmod(0o755)
    repo=ROOT
    env=dict(os.environ,PATH=str(d)+os.pathsep+os.environ['PATH'],GITHUB_SHA='a'*40,GITHUB_STEP_SUMMARY=str(d/'summary'),GITHUB_OUTPUT=str(d/'output'),CALLS=str(d/'calls'))
    r=subprocess.run(['bash',str(repo/'.github/scripts/release.sh'),'main'],env=env,text=True,capture_output=True)
    self.assertNotEqual(r.returncode,0,r.stdout+r.stderr)
    self.assertIn('::error::',r.stdout+r.stderr)
    self.assertFalse((d/'calls').exists())
    self.assertFalse((d/'output').exists())
if __name__=='__main__':unittest.main()
