# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Per-user trust pin, monotonic versions and durable receipts for sheng OTA."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import tempfile

import channel
from channel import require
import transport


class NotEnrolledError(ValueError):
    pass


def no_core():
    """Keep private owner inputs out of process core dumps and inherited subprocess limits."""
    if os.name=='posix':
        import resource
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))


def real_home():
    import pwd
    require(os.getuid()==os.geteuid()!=0,'Run the client as the signed-in user')
    result=Path(pwd.getpwuid(os.getuid()).pw_dir)
    require(result.is_absolute() and result.resolve(strict=True)==result,'Unsafe home directory')
    return result


def folder(path, *, create=False, private=True):
    if create:
        path.mkdir(mode=0o700,exist_ok=True)
    info=path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==os.geteuid() and
            not info.st_mode & (0o077 if private else 0o022) and path.resolve(strict=True)==path,
            'Use an owner-controlled directory without links')
    return path


def sync(path):
    fd=os.open(path,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path,data,*,replace=False):
    """Write one small record. The caller must hold the directory lock."""
    require(type(data) is bytes and 0<len(data)<=65536,'Invalid local record')
    if os.path.lexists(path):
        require(replace,'Existing local record')
        private_read(path)
    with tempfile.NamedTemporaryFile(mode='wb',dir=path.parent,delete=False) as out:
        tmp=Path(out.name)
        try:
            require(out.write(data)==len(data),'Short record write')
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        if replace:
            os.replace(tmp,path)
        else:
            transport.publish_once(tmp,path)
            if os.name=='nt':
                tmp.unlink()
        sync(path.parent)
        require(private_read(path)==data,'Local record verification failed')
    finally:
        tmp.unlink(missing_ok=True)


def private_read(path,limit=65536):
    before=path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid==os.geteuid() and
            not before.st_mode & 0o077 and before.st_nlink==1 and 0<before.st_size<=limit,
            'Invalid private file')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as src:
        require(os.path.samestat(before,os.fstat(src.fileno())),'File changed')
        data=src.read(limit+1)
        require(len(data)==before.st_size and before.st_mtime_ns==os.fstat(src.fileno()).st_mtime_ns,
                'Unstable local file')
        return data


def hash_file(path,limit):
    before=path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and 0<before.st_size<=limit,
            'Invalid release file')
    flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_BINARY',0)|getattr(os,'O_NONBLOCK',0)
    with os.fdopen(os.open(path,flags),'rb') as src:
        require(os.path.samestat(before,os.fstat(src.fileno())),'Release file changed')
        digest=hashlib.file_digest(src,'sha256').hexdigest()
        after=os.fstat(src.fileno())
        require(before.st_size==after.st_size and before.st_mtime_ns==after.st_mtime_ns,
                'Unstable release input')
    return dict(bytes=before.st_size,sha256=digest)


@contextmanager
def locked(directory):
    import fcntl
    fd=os.open(directory,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def validate_pin(pin):
    require(type(pin) is dict and pin.keys()=={'schema','key','url','hosts','min_sequence'} and
            type(pin['schema']) is int and pin['schema']==1 and type(pin['min_sequence']) is int and
            1<=pin['min_sequence']<=channel.MAX_SEQ,'Invalid enrollment')
    channel.key_bytes(channel.binary(pin['key'],32))
    hosts=pin['hosts']
    require(type(hosts) is list and len(hosts)<=8 and all(type(h) is str for h in hosts) and
            len(set(hosts))==len(hosts),'Invalid host list')
    for host in hosts:
        transport.validate_url('https://'+host+'/approved',(host,))
    if pin['url'] is not None:
        require(type(pin['url']) is str and len(pin['url'])<2048 and
                pin['url'].endswith('/release.json'),'Use a fixed release.json endpoint')
        transport.validate_url(pin['url'],hosts)
    else:
        require(not hosts,'An offline enrollment needs no remote hosts')
    return pin


def validate_local(obj):
    require(type(obj) is dict and obj.keys()=={'schema','pin','high','digest','apps','kernel','active','prior'} and
            type(obj['schema']) is int and obj['schema']==1 and
            type(obj['high']) is int and 0<=obj['high']<=channel.MAX_SEQ and
            type(obj['apps']) is int and 0<=obj['apps']<=obj['high'] and
            type(obj['digest']) is str and
            (channel.SHA.fullmatch(obj['digest']) if obj['high'] else not obj['digest']),
            'Bad local update history')
    validate_pin(obj['pin'])
    for role in ('kernel','active','prior'):
        entry=obj[role]
        if entry is None: continue
        require(type(entry) is dict and entry.keys()=={'sequence','revision','state','generation'} and
                entry['state'] in ('downloaded','staged','confirmed','rolled-back') and
                type(entry['generation']) is str and channel.SHA.fullmatch(entry['generation']),
                'Bad private download record')
        channel.check_head(entry['sequence'],entry['revision'])
        require(entry['sequence']<=obj['high'],'Unexpected local kernel version')
        require(role=='kernel' or entry['state']=='confirmed','Unverified active kernel history')
    if obj['prior']:
        require(obj['active'] and obj['prior']['sequence']<obj['active']['sequence'],'Invalid rollback history')
    return obj


class State:
    def __init__(self,home):
        self.home=home
        self.directory=home/'.sheng-ota'
        self.index=self.directory/'owner.json'
        self.desktop=home/'Applications'/'Sheng OTA'

    def read(self):
        folder(self.home,private=False)
        try:
            folder(self.directory)
            return validate_local(channel.decode(private_read(self.index)))
        except FileNotFoundError:
            raise NotEnrolledError('Install the owner public key before checking for releases') from None

    def write(self,record):
        save(self.index,channel.encode(validate_local(record)),replace=True)

    def enroll(self,key,expected_fingerprint,url,hosts,min_sequence):
        require(channel.fingerprint(key)==expected_fingerprint,'Publisher fingerprint mismatch')
        pin=validate_pin(dict(schema=1,key=channel.text64(key),url=url,
                              hosts=list(hosts),min_sequence=min_sequence))
        folder(self.home,private=False)
        folder(self.directory,create=True)
        with locked(self.directory):
            require(not any(self.directory.iterdir()),'Existing or incomplete enrollment. Preserve the original state.')
            initial=dict(schema=1,pin=pin,high=0,digest='',apps=0,kernel=None,active=None,prior=None)
            save(self.index,channel.encode(initial))

    def cache(self,sequence,*,create=False):
        require(type(sequence) is int and 0<sequence<=channel.MAX_SEQ,'Invalid version directory')
        return folder(self.directory/f'release-{sequence}',create=create)

    @staticmethod
    def check_version(state,document):
        seq=document['sequence']
        require(seq>=state['pin']['min_sequence'] and seq>=state['high'],'Stale release')
        if seq==state['high']:
            require(state['digest']==channel.generation(document),'Release number reused with different contents')
