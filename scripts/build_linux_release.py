"""Build a linux_debian or linux_mint candidate with a reviewed runtime; never publish or install it."""
import argparse
import ast
from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from scripts.linux_runtime_check import inspect_runtime, REVIEWED_QT_VERSION, SYSTEM_PYTHON, SYSTEM_QT_VERSION
from scripts.linux_build_process import run_build
from scripts.build_cleanup import locked_build
from scripts.app_update_release import file_sha256
from scripts import linux_release_layout as layout
from modules.platform_services.terminal_library import validate_linux_library
from modules.app_update_services.manifest import version_key
from scripts.release_metadata import metadata_path
from scripts.linux_variants import build_host_compatibility, get_variant


def application_version(root):
    for node in ast.parse((root/'main.py').read_bytes()).body:
        if isinstance(node,ast.Assign) and any(getattr(n,'id','')=='APP_VERSION' for n in node.targets):
            value=ast.literal_eval(node.value);version_key(value);return value
    raise ValueError('Application version is missing')


def plan(root=ROOT,variant=None):
    variant=get_variant(variant)
    if variant['name']=='linux_mint':
        requires=['Linux Mint 21/22 x86-64 (Ubuntu 22.04 build also runs on Mint 22; Ubuntu 24.04 build is Mint 22 only)','CPython 3.10',
                  'pinned application dependencies','PyInstaller 6.20.0',
                  'native-smoke-verified terminal with the selected runtime Qt','version-controlled assets']
    else:
        requires=['Debian 12/13 x86-64','verified private Python 3.10.22+ or Debian 13 system Python 3.13',
                  'pinned application dependencies','PyInstaller 6.20.0',
                  'native-smoke-verified terminal with the selected runtime Qt','version-controlled assets']
    return dict(platform='linux-x64',variant=variant['name'],version=application_version(root),format='onedir-unix-zip-candidate',
                requires=requires,
                publication=False,system_installation=False,desktop_validated=False,
                native_updater_enabled=False)


def preflight(root=ROOT,variant=None):
    variant=get_variant(variant)
    report=inspect_runtime(variant['name'])
    if not report.get('ready'):raise ValueError('Native build admission failed: '+'; '.join(report['errors']))
    if importlib.metadata.version('PyInstaller')!='6.20.0':
        raise ValueError('Use the reviewed PyInstaller 6.20.0 build dependency')
    host=report.get('host',{})
    system_profile=(variant['name']=='linux_debian' and host.get('release',{}).get('ID')=='debian'
                    and host.get('release',{}).get('VERSION_ID')=='13'
                    and tuple(host.get('python',[])[:2])==SYSTEM_PYTHON)
    qt_version=REVIEWED_QT_VERSION
    if system_profile:
        system_executable=Path('/usr/bin/python3.13').resolve()
        if (tuple(sys.version_info[:2])!=SYSTEM_PYTHON or Path(sys.base_prefix).resolve()!=Path('/usr')
                or Path(sys.executable).resolve()!=system_executable
                or Path(getattr(sys,'_base_executable',sys.executable)).resolve()!=system_executable):
            raise ValueError('Run this builder with the Debian 13 system interpreter or its system-site-packages virtual environment')
        if Path(sys.prefix).resolve()!=Path(sys.base_prefix).resolve():
            configuration=Path(sys.prefix)/'pyvenv.cfg'
            if configuration.is_symlink() or not configuration.is_file() or configuration.stat().st_size>65536:
                raise ValueError('Invalid system-site-packages virtual environment')
            settings={key.strip().lower():value.strip().lower() for line in configuration.read_text(encoding='utf-8').splitlines()
                      if '=' in line for key,value in [line.split('=',1)]}
            if settings.get('include-system-site-packages')!='true':
                raise ValueError('The Debian 13 build virtual environment must include system-site-packages')
        if '.'.join(str(report.get('versions',{}).get('PySide6','')).split('.')[:3])!=SYSTEM_QT_VERSION:
            raise ValueError('The Debian 13 system Qt dependency was not verified')
        qt_version=SYSTEM_QT_VERSION
    elif variant['name']=='linux_mint':
        # Mint builds freeze the Ubuntu 22.04 system Python 3.10 from a
        # project virtual environment; there is no private interpreter.
        if tuple(sys.version_info[:2])!=(3,10):
            raise ValueError('Run this builder with the Ubuntu 22.04 system Python 3.10')
    else:
        pointer=root/variant['runtime_pointer']
        with pointer.open('rb') as source:raw=source.read(65537)
        if len(raw)>65536:raise ValueError('Invalid private interpreter pointer')
        record=json.loads(raw)
        executable=Path(record['executable']).resolve()
        private=(root/variant['runtime_pointer']).parent
        if (record.get('status')!='private-runtime-verified' or not executable.is_relative_to(private)
                or executable!=Path(sys.executable).resolve()):
            raise ValueError('Run this builder with the verified private interpreter')
    library=validate_linux_library(root/'bin/router_terminal/libroutermanager_terminal.so')
    with library.with_suffix('.json').open('rb') as source:raw=source.read(1024*1024+1)
    if len(raw)>1024*1024:raise ValueError('Terminal provenance exceeds its limit')
    terminal=json.loads(raw)
    if (terminal.get('status')!='installed-and-native-smoke-verified'
            or terminal.get('native_smoke_passed') is not True
            or terminal.get('platform')!='linux-x64' or terminal.get('qt_version')!=qt_version
            or terminal.get('sha256')!=file_sha256(library)):
        raise ValueError('The terminal lacks matching native smoke evidence')
    from scripts.build_linux_terminal import source_inputs
    if terminal.get('source_sha256')!=source_inputs(root/'native/router_terminal'):
        raise ValueError('The native terminal sources changed since their last smoke test')
    # Native builds should use a committed checkout for assets; never silently
    # omit new icons or accidentally include custom images from a running app.
    pending=subprocess.check_output(['git','-C',str(root),'ls-files','--others','--exclude-standard',
                                     '--','images','themes','bin/openwrt_compatible','tools'],timeout=15)
    if pending:raise ValueError('Version-control intended release assets before building')
    return dict(runtime=report,terminal_sha256=terminal['sha256'],qt_version=qt_version,
                build_profile=('debian13-system' if system_profile else
                               'mint-ubuntu2204-system' if variant['name']=='linux_mint' else 'debian12-private'),
                debian12_validated=False)


def environment(home=None):
    allowed=('PATH','HOME','LANG','LC_ALL','TMPDIR','TZ')
    value={name:os.environ[name] for name in allowed if name in os.environ}
    value.update(PYTHONIOENCODING='utf-8',PYINSTALLER_RESET_ENVIRONMENT='1')
    if home is not None:
        value.update(HOME=str(home),XDG_CONFIG_HOME=str(home/'config'),XDG_STATE_HOME=str(home/'state'),
                     XDG_DATA_HOME=str(home/'data'),XDG_CACHE_HOME=str(home/'cache'),
                     ROUTERMANAGER_USER_CONFIG_DIR=str(home/'config/LuXiaoGuan'),QT_QPA_PLATFORM='offscreen')
    return value


@locked_build
def build_candidate(variant=None):
    variant=get_variant(variant)
    admission=preflight(ROOT,variant['name'])
    version=application_version(ROOT)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    stage=ROOT/variant['stage_root']/(version+'_'+stamp+'_'+uuid.uuid4().hex[:8])
    if (not stage.resolve().is_relative_to(ROOT) or any(layout.linked(p) for p in stage.parents if p.is_relative_to(ROOT))):
        raise ValueError('Linked or escaped Linux build stage')
    stage.mkdir(parents=True)
    report=dict(plan(ROOT,variant['name']),status='building',admission=admission,stage=str(stage))
    try:
        run_build([sys.executable,'-m','PyInstaller','--clean','--noconfirm',
                   '--distpath',str(stage/'dist'),'--workpath',str(stage/'pyinstaller'),
                   str(ROOT/variant['spec'])],stage,'freeze',1800,environment())
        package=stage/'dist/LuXiaoGuan'
        layout.seed_assets(ROOT,package,variant['name'])
        from modules.platform_services.linux_update_admission import ADMISSION,NATIVE_MODULES
        run_build([sys.executable,str(ROOT/'scripts/run_compatibility_audit.py'),'--output',str(stage/'native-updater-checks'),
                   '--timeout','120','--workers','2',*NATIVE_MODULES],stage,'native-updater-checks',900,environment())
        checks=json.loads((stage/'native-updater-checks/summary.json').read_text(encoding='utf-8'))['modules']
        if (set(row['module'] for row in checks)!=set(NATIVE_MODULES) or len(checks)!=len(NATIVE_MODULES)
                or any(row['status']!='passed' or row['tests']<1 or row['skipped'] for row in checks)):
            raise ValueError('Native Linux updater checks did not pass completely')
        admission=package/ADMISSION;admission.parent.mkdir(parents=True,exist_ok=True)
        admission.write_text(json.dumps(dict(schema=1,platform='linux-x64',variant=variant['name'],protocol=1,native_checks_passed=True,modules=list(NATIVE_MODULES)))+'\n',encoding='utf-8')
        admission.chmod(0o644)
        layout.write_baseline(package,version,variant['name'])
        report.update(layout.verify_files(package,version,variant=variant['name']))
        with tempfile.TemporaryDirectory(prefix='routermanager-linux-smoke-') as temporary:
            env=environment(Path(temporary))
            run_build([str(package/'LuXiaoGuan'),'--smoke-test-ssh-dependencies'],stage,'ssh-smoke',60,env)
            run_build([str(package/'LuXiaoGuan'),'--smoke-test'],stage,'gui-smoke',90,env)
        archive=stage/('LuXiaoGuan_v'+version+'_'+variant['archive_tag']+'_'+stamp+'.zip')
        report.update(layout.make_zip(package,archive,version))
        report.update(status='candidate-built-desktop-acceptance-pending',archive=str(archive),
                      sha256=file_sha256(archive),frozen_smoke_checks=['ssh-dependencies','six-pages-and-settings'],
                      native_validated=True,native_updater_enabled=True)
        return report
    except BaseException as exc:
        report.update(status='failed',error=type(exc).__name__+': '+str(exc));raise
    finally:
        record=stage/'report.json'
        record.write_text(json.dumps(report,indent=2,ensure_ascii=True)+'\n',encoding='utf-8')
        try:
            if report['status']=='candidate-built-desktop-acceptance-pending':
                from scripts.build_cleanup import cleanup_linux_candidates
                report['local_build_cleanup']=cleanup_linux_candidates(ROOT,stage)
            else:
                from scripts.build_cleanup import cleanup_failed_linux_candidate
                report['local_build_cleanup']=cleanup_failed_linux_candidate(ROOT,stage)
        except (OSError,ValueError) as cleanup_error:
            report['cleanup_pending']=type(cleanup_error).__name__+': '+str(cleanup_error)
        record.write_text(json.dumps(report,indent=2,ensure_ascii=True)+'\n',encoding='utf-8')
        if report['status']=='candidate-built-desktop-acceptance-pending':
            host=report.get('admission',{}).get('runtime',{}).get('host',{})
            descriptor=dict(schema=1,product='RouterManager',platform='linux-x64',variant=variant['name'],version=version,
                            build_host={'id':host.get('release',{}).get('ID'),
                                        'version_id':host.get('release',{}).get('VERSION_ID')},
                            mint_compatibility=build_host_compatibility(variant['name'],host.get('release',{})),
                            archive=archive.name,size=archive.stat().st_size,sha256=report['sha256'],
                            native_validated=True,desktop_validated=False,
                            verification='Native updater regressions, package integrity and frozen offscreen startup passed; desktop acceptance is owned by the user')
            for suffix,value in (('.release.json',descriptor),('.report.json',report)):
                destination=metadata_path(archive,suffix)
                destination.parent.mkdir(parents=True,exist_ok=True)
                destination.write_text(json.dumps(value,indent=2,ensure_ascii=True)+'\n',encoding='utf-8')


def deliver(report, destination_root):
    """Copy only this successful build and its exact metadata to the delivery checkout."""
    if report.get('native_validated') is not True:
        raise ValueError('Only a successful native build can be delivered')
    archive=Path(report['archive'])
    if archive.is_symlink() or file_sha256(archive)!=report['sha256']:
        raise ValueError('Archive changed before delivery')
    destination_root=Path(destination_root).resolve(strict=True)
    pairs=[(archive,destination_root/'dist'/archive.name)]
    pairs.extend((metadata_path(archive,suffix),destination_root/metadata_path(archive,suffix).relative_to(ROOT))
                 for suffix in ('.release.json','.report.json'))
    for source,destination in pairs:
        if source.is_symlink() or any(p.is_symlink() for p in (destination,*destination.parents)):
            raise ValueError('Linked release delivery path')
        destination.parent.mkdir(parents=True,exist_ok=True)
        if destination.exists():
            if file_sha256(source)!=file_sha256(destination):
                raise FileExistsError('Conflicting release delivery: '+str(destination))
            continue
        temporary=destination.with_name(destination.name+'.part')
        created=False
        try:
            with temporary.open('xb') as output,source.open('rb') as input_file:
                created=True
                shutil.copyfileobj(input_file,output,1024*1024)
            if file_sha256(source)!=file_sha256(temporary):
                raise ValueError('Release delivery checksum mismatch')
            temporary.replace(destination)
        finally:
            if created:temporary.unlink(missing_ok=True)
    return str(pairs[0][1])


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--plan',action='store_true',help='Read-only candidate profile')
    action.add_argument('--build',action='store_true',help='Native build; no publication or installation')
    parser.add_argument('--delivery-root',type=Path,help='Copy this build and metadata to another checkout')
    parser.add_argument('--variant',default='linux_debian',choices=('linux_debian','linux_mint'),
                        help='Linux release variant (default: linux_debian, the former plain linux release)')
    args=parser.parse_args(argv)
    if args.delivery_root and not args.build:parser.error('--delivery-root requires --build')
    value=plan(ROOT,args.variant) if args.plan else build_candidate(args.variant)
    if args.delivery_root:value['delivered_archive']=deliver(value,args.delivery_root)
    print(json.dumps(value,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
