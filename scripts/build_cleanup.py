"""Keep one verified local build and discard reproducible staging copies."""
import argparse
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
import sys
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from scripts.linux_variants import VARIANTS, stage_roots
STAGE = re.compile(r'[0-9]+(?:\.[0-9]+)*(?:_[a-z0-9]+)?_([0-9]{8}_[0-9]{6})')
OFFLINE_PARTS = ('bundle', 'metadata', 'http-cache', 'completed_profiles')


def locked_build(function):
    """Serialize build staging and manual cleanup on this host."""
    @wraps(function)
    def wrapped(*args,**kwargs):
        path=ROOT/'build/local-build.lock';path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('a+b') as handle:
            if handle.tell()==0:handle.write(b'0');handle.flush()
            handle.seek(0)
            try:
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError:
                raise ValueError('Another local build or cleanup is running') from None
            try:return function(*args,**kwargs)
            finally:
                handle.seek(0)
                if os.name=='nt':msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
                else:fcntl.flock(handle,fcntl.LOCK_UN)
    return wrapped


def digest(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):
            value.update(block)
    return value.hexdigest()


def guarded(root,path):
    input_root=Path(root).absolute()
    root=input_root.resolve(strict=True)
    path=Path(path).absolute()
    resolved=path.resolve(strict=True)
    build=root/'build'
    if resolved == build or not resolved.is_relative_to(build):
        raise ValueError('Cleanup path escaped build or contains a link: '+str(path))
    if path.is_relative_to(input_root):
        traversal_root=input_root
    elif path.is_relative_to(root):
        traversal_root=root
    else:
        raise ValueError('Cleanup path is outside the requested root: '+str(path))
    for parent in (path,*path.parents):
        if parent == traversal_root:
            break
        info=parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ValueError('Cleanup does not follow reparse points: '+str(parent))
    for current,dirs,files in os.walk(path,followlinks=False) if path.is_dir() else ():
        for name in dirs+files:
            item=Path(current)/name
            info=item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
                raise ValueError('Linked cleanup descendant: '+str(item))
    return resolved


def bytes_used(path):
    if path.is_file():return path.stat().st_size
    return sum((Path(current)/name).stat().st_size
               for current,dirs,files in os.walk(path,followlinks=False) for name in files)


def verified_zip(path,sha256):
    path=Path(path)
    if not path.is_file() or not re.fullmatch(r'[0-9a-f]{64}',str(sha256)) or digest(path)!=sha256:
        raise ValueError('Retained delivery ZIP is missing or differs from its build report: '+str(path))
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:raise ValueError('Retained delivery ZIP has a CRC error')
    return path


def release_candidates(root,keep_stage=None):
    root=Path(root).resolve();base=root/'build/releases';stages=[]
    if not base.exists():return [],None
    for path in base.iterdir():
        if not path.is_dir() or not STAGE.fullmatch(path.name):continue
        guarded(root,path)
        report=path/'report.json'
        if not report.is_file():continue
        data=json.loads(report.read_text(encoding='utf-8'))
        stages.append((path,data))
    complete=[(p,d) for p,d in stages if d.get('status')=='complete' and d.get('zip_crc_verified') is True]
    if not complete:
        failed=[p for p,d in stages if d.get('status')=='failed']
        keep=max(failed,key=lambda p:STAGE.fullmatch(p.name)[1]) if failed else None
        return [p for p in failed if p!=keep],keep
    if keep_stage is None:
        keep,data=max(complete,key=lambda row:STAGE.fullmatch(row[0].name)[1])
    else:
        keep=Path(keep_stage).resolve()
        data=next((d for p,d in complete if p==keep),None)
        if data is None:raise ValueError('Requested retained build is not complete')
    archive=Path(data['archive']).resolve()
    if not archive.is_relative_to(root/'dist'):raise ValueError('Retained archive is outside delivery')
    verified_zip(archive,data['sha256'])
    candidates=[p for p,d in stages if p!=keep and d.get('status') in ('complete','failed')]
    return candidates,keep


def publishing_candidates(root,keep_folder=None):
    root=Path(root).resolve();base=root/'build/publishing/application'
    if not base.exists():return [],None
    folders=[p for p in base.iterdir() if p.is_dir() and re.fullmatch(r'[0-9a-f]{64}',p.name)]
    if not folders:return [],None
    if keep_folder is not None:
        keep=Path(keep_folder).resolve()
        if keep.parent!=base or keep not in folders:raise ValueError('Unexpected publication cache')
    else:
        published=[]
        for p in folders:
            record=p/'publication.json'
            if record.is_file():
                data=json.loads(record.read_text(encoding='utf-8'))
                if data.get('status')=='published-and-client-verified':published.append(p)
        if not published:return [],None
        keep=max(published,key=lambda p:(p/'publication.json').stat().st_mtime_ns)
    return [p/'blobs' for p in folders if p!=keep and (p/'blobs').is_dir()],keep


def offline_candidates(root,folder,delivery=None):
    root=Path(root).resolve();folder=Path(folder).resolve()
    guarded(root,folder)
    report=folder/'report.json'
    if not report.is_file():return []
    data=json.loads(report.read_text(encoding='utf-8'))
    if data.get('complete') is not True:return []
    sha=data.get('zip_sha256')
    if delivery is None:
        matches=[p for p in (root/'dist').glob('openwrt_*/*.zip')
                 if p.stat().st_size==data.get('zip_bytes') and digest(p)==sha]
        if not matches:return []
        delivery=matches[0]
    delivery=Path(delivery).resolve()
    if not delivery.is_relative_to(root/'dist'):raise ValueError('Offline delivery is outside dist')
    verified_zip(delivery,sha)
    result=[folder/name for name in OFFLINE_PARTS if (folder/name).exists()]
    # Remove a staged ZIP only when the delivered copy has exactly the same bytes.
    for staged in folder.glob('*.zip'):
        candidates=[p for p in (root/'dist').glob('openwrt_*/*.zip') if p.stat().st_size==staged.stat().st_size]
        if candidates:
            staged_hash=digest(staged)
            duplicate=next((p for p in candidates if digest(p)==staged_hash),None)
            if duplicate is not None:
                verified_zip(duplicate,staged_hash)
                result.append(staged)
    return result


def allowed_target(root,path):
    parts=Path(path).resolve().relative_to(Path(root).resolve()/'build').parts
    if len(parts)==2 and parts[0]=='releases' and STAGE.fullmatch(parts[1]):return True
    if (len(parts)==4 and parts[:2]==('publishing','application')
            and re.fullmatch(r'[0-9a-f]{64}',parts[2]) and parts[3]=='blobs'):return True
    if (len(parts)==2 and parts[0].startswith('openwrt-')
            and (parts[1] in OFFLINE_PARTS or parts[1].endswith('.zip'))):return True
    return parts==('compatibility-audit','superseded')


def remove_candidates(root,paths,apply=False):
    removed=[];skipped=[];total=0
    for candidate in paths:
        if not allowed_target(root,candidate):raise ValueError('Cleanup target is outside the generated-data allowlist')
        path=guarded(root,candidate)
        size=bytes_used(path)
        if apply:
            # Validate again immediately before each recursive removal.
            path=guarded(root,path)
            try:
                if path.is_dir():shutil.rmtree(path)
                else:path.unlink()
            except OSError as exc:
                skipped.append({'path':str(path),'error_type':type(exc).__name__})
                continue
        removed.append({'path':str(path),'bytes':size})
        total+=size
    return {'applied':apply,'bytes':total,'paths':removed,'skipped':skipped}


def cleanup_releases(root=ROOT,keep_stage=None,apply=True):
    candidates,keep=release_candidates(root,keep_stage)
    result=remove_candidates(root,candidates,apply)
    result['retained']=str(keep) if keep else None
    if apply:
        from scripts.workspace_build_retention import cleanup_workspace_build
        result['workspace_build']=cleanup_workspace_build(root)
        if keep_stage is not None:
            from scripts.build_cache_retention import cleanup_registered
            result['registered_caches']=cleanup_registered(root, apply=True)
    return result


def cleanup_failed_build(root,stage):
    root=Path(root).resolve();stage=guarded(root,stage)
    # Preserve a single small failure record while releasing failed staging data.
    folder=root/'build/last-build-failure';folder.mkdir(exist_ok=True)
    guarded(root,folder)
    for name in ('report.json','pyinstaller.log','ssh-smoke.log','gui-smoke.log','updater-smoke.log','gpo-smoke.log'):
        source=stage/name;target=folder/name
        if source.is_file():
            if target.exists():guarded(root,target)
            shutil.copy2(source,target)
    return cleanup_releases(root)


def cleanup_publishing(root=ROOT,keep_folder=None,apply=True):
    candidates,keep=publishing_candidates(root,keep_folder)
    result=remove_candidates(root,candidates,apply)
    result['retained']=str(keep) if keep else None
    return result


def cleanup_offline(root,folder,delivery):
    root=Path(root).resolve();folder=Path(folder).resolve()
    if not folder.is_relative_to(root/'build'):return {'applied':False,'reason':'external_build_directory'}
    return remove_candidates(root,offline_candidates(root,folder,delivery),True)


@locked_build
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    candidates,keep=release_candidates(ROOT)
    publication,published=publishing_candidates(ROOT)
    candidates+=publication
    for folder in sorted((ROOT/'build').glob('openwrt-*')):
        if folder.is_dir():candidates+=offline_candidates(ROOT,folder)
    obsolete=ROOT/'build/compatibility-audit/superseded'
    if obsolete.is_dir():candidates.append(obsolete)
    result=remove_candidates(ROOT,candidates,args.apply)
    from scripts.workspace_build_retention import cleanup_workspace_build
    result['workspace_build']=cleanup_workspace_build(ROOT,apply=args.apply)
    from scripts.build_cache_retention import cleanup_registered
    result['registered_caches']=cleanup_registered(ROOT,apply=args.apply)
    result.update(retained_build=str(keep),retained_publication_cache=str(published))
    target=ROOT/'build/local-cleanup.json'
    target.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()


LINUX_CANDIDATE = re.compile(r'[0-9]+(?:\.[0-9]+)*(?:_[a-z0-9]+)?_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}')
LINUX_COMPLETE = 'candidate-built-desktop-acceptance-pending'


def _linux_bases(root):
    bases = []
    for name in VARIANTS:
        bases.extend(root / relative for relative in stage_roots(name))
    return bases


def _linux_stage(root, stage):
    root = Path(root).resolve(strict=True); stage = Path(stage).absolute()
    if stage.parent not in _linux_bases(root) or not LINUX_CANDIDATE.fullmatch(stage.name) or stage.resolve() != stage:
        raise ValueError('Unexpected Linux candidate cleanup target')
    for path in (stage, *stage.parents):
        if path == root: break
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Linked Linux candidate ancestor')
    # PyInstaller Linux output contains internal relative library links. They may
    # be unlinked during cleanup, but never traversed, and cannot escape stage.
    for current, dirs, files in os.walk(stage, followlinks=False):
        for name in dirs + files:
            path = Path(current) / name; info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                if not path.resolve().is_relative_to(stage):
                    raise ValueError('External Linux candidate link')
            elif getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Linux candidate reparse point')
    return stage


def cleanup_linux_candidates(root, keep_stage=None, *, keep_failed=None, apply=True):
    """Keep one verified candidate per Linux variant, independently of Windows releases.

    Only the stage root containing the retained/failed candidate is pruned;
    the other variant's candidates and the legacy pre-rename Debian root are
    never deleted by a build of a different variant.
    """
    root = Path(root).resolve()
    anchor = keep_stage if keep_stage is not None else keep_failed
    if anchor is not None:
        bases = [Path(anchor).absolute().parent]
    else:
        bases = [base for base in _linux_bases(root) if base.is_dir()]
    if not bases or not any(base.is_dir() for base in bases):
        return dict(retained=None, paths=[])
    results = [ _cleanup_linux_base(root, base, keep_stage, keep_failed, apply)
                for base in bases if base.is_dir() ]
    retained = next((row['retained'] for row in results if row['retained']), None)
    return dict(retained=retained,
                paths=[path for row in results for path in row['paths']])


def _cleanup_linux_base(root, base, keep_stage, keep_failed, apply):
    rows = []
    for stage in base.iterdir():
        if not LINUX_CANDIDATE.fullmatch(stage.name): continue
        _linux_stage(root, stage)
        record = stage / 'report.json'
        if not record.is_file() or record.is_symlink() or record.stat().st_size > 1024 * 1024: continue
        data = json.loads(record.read_text(encoding='utf-8'))
        if data.get('platform') == 'linux-x64': rows.append((stage, data))
    complete = [(p,d) for p,d in rows if d.get('status') == LINUX_COMPLETE and d.get('zip_crc_verified') is True]
    if keep_stage is None:
        kept = max(complete, key=lambda row:row[0].name[-24:]) if complete else None
    else:
        kept = next((row for row in complete if row[0] == Path(keep_stage).absolute()), None)
        if kept is None: raise ValueError('Retained Linux candidate is not verified')
    if kept:
        stage, data = kept
        archive = Path(data['archive']).absolute()
        if archive.parent != stage or archive.is_symlink(): raise ValueError('Candidate archive escaped its stage')
        verified_zip(archive, data['sha256'])
    failed = [p for p,d in rows if d.get('status') == 'failed']
    last_failed = Path(keep_failed).absolute() if keep_failed is not None else (max(failed, key=lambda path:path.name[-24:]) if failed else None)
    if keep_failed is not None and last_failed not in failed: raise ValueError('Retained Linux failure is missing')
    obsolete = [p for p,d in rows if p != (kept[0] if kept else None) and p != last_failed
                and d.get('status') in {LINUX_COMPLETE, 'failed'}]
    # Revalidate the complete target set before the first deletion.
    for path in obsolete: _linux_stage(root, path)
    if apply:
        for path in obsolete: shutil.rmtree(_linux_stage(root, path))
    return dict(retained=str(kept[0]) if kept else None, paths=[str(p) for p in obsolete])


def cleanup_failed_linux_candidate(root, stage):
    """Drop only this failed candidate's reproducible directories, keeping logs."""
    stage = _linux_stage(root, stage)
    record_path = stage / 'report.json'
    if record_path.is_symlink(): raise ValueError('Linked candidate report')
    with record_path.open('rb') as source: raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024: raise ValueError('Candidate report exceeds its limit')
    record = json.loads(raw)
    if record.get('platform') != 'linux-x64' or record.get('status') != 'failed':
        raise ValueError('Only a recorded failed Linux candidate may be pruned')
    paths = [stage / name for name in ('dist', 'pyinstaller') if (stage / name).exists()]
    for path in paths:
        if path.is_symlink() or not path.is_dir(): raise ValueError('Unexpected failed build directory')
    version, date, clock, run = stage.name.rsplit('_', 3)
    tags = ['linux-x64'] + [variant['archive_tag'] for variant in VARIANTS.values()]
    archives = [stage / ('LuXiaoGuan_v' + version + '_' + tag + '_' + date + '_' + clock + '.zip')
                for tag in tags]
    for archive in archives:
        if archive.exists() and (archive.is_symlink() or not archive.is_file()):
            raise ValueError('Unexpected failed candidate archive')
    for path in paths: shutil.rmtree(path)
    for archive in archives: archive.unlink(missing_ok=True)
    return cleanup_linux_candidates(root, keep_failed=stage)
