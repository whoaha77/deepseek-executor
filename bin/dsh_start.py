"""Start the pinned official DSH Web app independently of a Codex turn."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import webbrowser

sys.path.insert(0,str(Path(__file__).resolve().parent))
from dsh_bridge import API, BridgeError, PROTECTED_ROOTS, _is_within

ROOT=Path(__file__).resolve().parents[1]
VERSION='0.2.0-rc.2'
_SERVICE_PROCESS=None

def _record_lifecycle(state,event,pid,return_code=None):
    try:
        record=dict(at=datetime.now(timezone.utc).isoformat(),pid=pid,event=event)
        if return_code is not None:
            record['return_code']=return_code
            record['return_code_hex']=format(return_code & 0xFFFFFFFF,'X')
        path=Path(state)/'lifecycle.jsonl'
        with path.open('a',encoding='utf-8') as handle:
            handle.write(json.dumps(record,ensure_ascii=False)+'\n')
    except OSError:
        pass

def start(state,home=None,port=3088,open_browser=False):
    global _SERVICE_PROCESS
    state=Path(state).resolve()
    if type(port) is not int or not 1<=port<=65535:raise BridgeError('invalid port')
    if any(_is_within(state,p) for p in PROTECTED_ROOTS):raise BridgeError('protected state')
    previous={}
    metadata=state/'process.json'
    if metadata.exists():
        previous=json.loads(metadata.read_text(encoding='utf-8'))
        try:
            api=API(state);api.rpc('session/modelCatalog',{})
        except Exception:
            pass
        else:
            if home and Path(home).resolve()!=Path(previous['home']).resolve():raise BridgeError('active home differs')
            if open_browser:webbrowser.open(api.launch)
            return dict(status='ready',reused=True,base_url=api.base,pid=previous['pid'])
    home=Path(home or previous.get('home') or os.environ.get('DSH_RELAY_HOME') or state/'home').resolve()
    if any(_is_within(home,p) for p in PROTECTED_ROOTS):raise BridgeError('protected home')
    runtime=ROOT/'state/dsh/runtime/node_modules/@deepseek-ai/dsh'
    package=runtime/'package.json'
    if not package.is_file() or json.loads(package.read_text())['version']!=VERSION:
        raise BridgeError('install pinned official runtime first; see docs/dsh-relay.md')
    node=shutil.which('node')
    if not node:raise BridgeError('Node.js is unavailable')
    with socket.socket() as probe:probe.bind(('127.0.0.1',port))
    from ask import load_key
    env=dict(os.environ,DSH_HOME=str(home),DEEPSEEK_API_KEY=load_key())
    env.pop('OPENAI_API_KEY',None)
    temp_root=Path(os.environ.get('DSH_TEMP_ROOT') or Path(state.anchor)/'dsh-temp').resolve()
    temp_root.mkdir(parents=True,exist_ok=True)
    env.update(TMP=str(temp_root),TEMP=str(temp_root),TMPDIR=str(temp_root))
    state.mkdir(parents=True,exist_ok=True);home.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    stdout=state/'web.stdout.log';stderr=state/'web.stderr.log'
    for path in (metadata,stdout,stderr):
        if path.exists():shutil.copy2(path,path.with_name(path.name+'.bak-'+stamp))
    # Escape a caller's Windows job so closing Codex cannot kill the DSH service.
    flags=(subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.CREATE_BREAKAWAY_FROM_JOB) if os.name=='nt' else 0
    with stdout.open('wb') as out,stderr.open('wb') as err:
        child=subprocess.Popen([node,str(runtime/'lib/bin.js'),'--profile','web','--no-open','--port',str(port)],
            cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
            creationflags=flags,start_new_session=(os.name!='nt'))
        _SERVICE_PROCESS=child
    metadata.write_text(json.dumps(dict(pid=child.pid,port=port,home=str(home),cwd=str(ROOT),started=time.time())),encoding='utf-8')
    deadline=time.monotonic()+90
    while time.monotonic()<deadline:
        if child.poll() is not None:raise BridgeError('DSH exited; inspect private stderr log')
        try:
            api=API(state);api.rpc('session/modelCatalog',{})
        except Exception:
            time.sleep(.5)
        else:
            if open_browser:webbrowser.open(api.launch)
            return dict(status='ready',reused=False,base_url=api.base,pid=child.pid)
    raise BridgeError('startup not yet ready; preserve logs and retry status, not a second launch')

def independent_windows_start(state,home=None,port=3088,open_browser=False):
    state=Path(state).resolve()
    if type(port) is not int or not 1<=port<=65535:raise BridgeError('invalid port')
    if any(_is_within(state,p) for p in PROTECTED_ROOTS):raise BridgeError('protected state')
    # WMI creates the bootstrap outside the calling app's kill-on-close job.
    try:
        api=API(state);api.rpc('session/modelCatalog',{})
    except Exception:
        pass
    else:
        if open_browser:webbrowser.open(api.launch)
        info=json.loads((Path(state)/'process.json').read_text(encoding='utf-8'))
        if home and Path(home).resolve()!=Path(info['home']).resolve():raise BridgeError('active home differs')
        return dict(status='ready',reused=True,base_url=api.base,pid=info['pid'])
    args=[sys.executable,str(Path(__file__).resolve()),'--independent-child','--state',str(Path(state).resolve()),'--port',str(port)]
    if home:args.extend(['--home',str(Path(home).resolve())])
    command_line=subprocess.list2cmdline(args)
    quote=lambda value:"'"+value.replace("'","''")+"'"
    command="$ErrorActionPreference='Stop'; $startup=New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}; $result=Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine="+quote(command_line)+";CurrentDirectory="+quote(str(ROOT))+";ProcessStartupInformation=$startup}; if($result.ReturnValue -ne 0){exit 1}"
    subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',command],check=True,creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
    deadline=time.monotonic()+100
    while time.monotonic()<deadline:
        try:
            api=API(state);api.rpc('session/modelCatalog',{})
        except Exception:
            time.sleep(.5)
        else:
            if open_browser:webbrowser.open(api.launch)
            info=json.loads((Path(state)/'process.json').read_text(encoding='utf-8'))
            return dict(status='ready',reused=False,base_url=api.base,pid=info['pid'],independent_bootstrap=True)
    raise BridgeError('independent startup not ready; inspect private logs before retry')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state',type=Path,default=ROOT/'state/dsh')
    p.add_argument('--home',type=Path)
    p.add_argument('--port',type=int,default=3088)
    p.add_argument('--open',action='store_true')
    p.add_argument('--independent-child',action='store_true',help=argparse.SUPPRESS)
    a=p.parse_args()
    try:
        launch=independent_windows_start if os.name=='nt' and not a.independent_child else start
        result=launch(a.state,a.home,a.port,a.open)
    except Exception as error:
        print('DSH startup failed: '+type(error).__name__+'; inspect local prerequisites and private logs.',file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False));sys.stdout.flush()
    if a.independent_child and _SERVICE_PROCESS is not None:
        _record_lifecycle(a.state,'ready',_SERVICE_PROCESS.pid)
        return_code=_SERVICE_PROCESS.wait()
        _record_lifecycle(a.state,'exited',_SERVICE_PROCESS.pid,return_code)
    return 0

if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8');sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())

