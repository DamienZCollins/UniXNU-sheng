#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the real safety checks and transaction on synthetic GPT windows.

Never enumerate, open or write a device. No fastboot, qbootctl or system
management command runs. All process and block inputs use fixtures.
"""
from contextlib import nullcontext, redirect_stdout, redirect_stderr
from io import StringIO
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys
import tempfile
from unittest import TestCase, main
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('fixtures',Path(__file__).with_name('check-sheng-slots.py'))
fixtures=importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
import repair
import rearm
import slot_transaction as tx
gpt,linux,slots = fixtures.gpt, fixtures.linux, fixtures.slots
N,B = fixtures.BLOCKS,fixtures.B


class Memory:
    def __init__(self, window):
        self.window=window
        self.operations=[]
        self.stop=0
        self.torn=0
        self.fail_flush=False
        self.wrong_read=False
        self.swapped=False

    def check(self):
        if self.swapped:
            raise ValueError('different disk')

    def windows(self):
        if self.wrong_read and self.operations:
            return fixtures.flip(self.window,10)
        return self.window

    def write_sector(self,index,block):
        assert 1<=index<11 and len(block)==B
        gpt.copy_at(self.window,N,index<gpt.FRONT)
        self.operations.append(index)
        pos=index*B
        if len(self.operations)==self.stop:
            self.window=self.window[:pos]+block[:self.torn]+self.window[pos+self.torn:]
            raise OSError('short write')
        self.window=self.window[:pos]+block+self.window[pos+B:]

    def sync(self):
        if self.fail_flush:
            raise OSError('flush failed')


class Transactions(TestCase):
    def test_no_competing_system_marker(self):
        with patch.object(tx.Path,'is_dir',return_value=True),patch.object(tx.subprocess,'run') as run:
            for load,active,unit,ok in (('not-found','inactive','',True),('masked','inactive','masked',True),
                                       ('loaded','inactive','disabled',True),('loaded','inactive','enabled',False),
                                       ('loaded','inactive','static',False),('loaded','activating','disabled',False),
                                       ('loaded','active','enabled',False),('error','inactive','',False)):
                run.return_value=SimpleNamespace(returncode=0,stdout=(
                    f'LoadState={load}\nActiveState={active}\nUnitFileState={unit}\n').encode())
                if ok:
                    tx.check_markers()
                else:
                    with self.assertRaises(ValueError):
                        tx.check_markers()
            run.return_value=SimpleNamespace(returncode=1,stdout=b'')
            with self.assertRaises(ValueError):
                tx.check_markers()
            for call in run.call_args_list:
                self.assertEqual(call.args[0][0:2],['/usr/bin/systemctl','show'])

    def test_only_verified_boot_and_checksums(self):
        for slot,flags,indices in [('a',(0x17,0x3a),[6,10,2,1]),('b',(0x3a,0x0f),[8,10,4,1])]:
            old=fixtures.image(flags)
            memory=Memory(old)
            after=tx.execute(memory,old,N,slot)
            self.assertEqual(memory.operations,indices)
            self.assertEqual(after,gpt.stages(old,N,slot)[-1])
            self.assertEqual(tx.execute(memory,old,N,slot),after)
            self.assertEqual(tx.execute(memory,after,N,slot),after)
            self.assertEqual(memory.operations,indices)
            with self.assertRaises(ValueError):
                tx.execute(memory,old,N,slot,undo=True)
            self.assertEqual(memory.operations,indices)
            self.assertEqual([tx.address(i,N)//B for i in indices],
                             [N-5+(indices[0]-6),N-1,indices[2],1])
        for i in (-1,0,11,320,True,None):
            with self.assertRaises(ValueError):
                tx.address(i,N)

    def test_all_remaining_counts_and_priorities(self):
        for slot in 'ab':
            for pri in range(4):
                for count in range(8):
                    for marked in (0,64):
                        for unusable in (0,128):
                            flags=pri|4|(count<<3)|marked|unusable
                            old=fixtures.image((flags,0x3a) if slot=='a' else (0x3a,flags))
                            memory=Memory(old)
                            if not pri or unusable or not (count or marked):
                                with self.assertRaises(ValueError):
                                    tx.execute(memory,old,N,slot)
                                self.assertFalse(memory.operations)
                            else:
                                after=tx.execute(memory,old,N,slot)
                                self.assertEqual(gpt.inspect(after,N)[slot].flags,flags|64)
                                self.assertEqual(len(memory.operations),0 if marked else 4)

    def test_interruption_at_every_distinct_byte(self):
        checked=0
        for slot,flags in [('a',(0x17,0x3a)),('b',(0x3a,0x0f))]:
            old=fixtures.image(flags)
            changes=gpt.stages(old,N,slot)
            previous=old
            for step,after in enumerate(changes,1):
                cuts={0,B}
                for i,(l,r) in enumerate(zip(previous,after)):
                    if l!=r:
                        cuts.add(i%B+1)
                for cut in cuts:
                    with self.subTest(slot=slot,step=step,cut=cut):
                        memory=Memory(old)
                        memory.stop, memory.torn=step,cut
                        with self.assertRaises(tx.Interrupted):
                            tx.execute(memory,old,N,slot)
                        memory.stop=0
                        if memory.window==changes[-1]:
                            with self.assertRaises(ValueError):
                                tx.execute(memory,old,N,slot,undo=True)
                        else:
                            self.assertEqual(tx.execute(memory,old,N,slot,undo=True),old)
                            self.assertEqual(memory.window,old)
                        checked+=1
                previous=after
        self.assertGreaterEqual(checked,40)

    def test_failures_do_not_continue(self):
        old=fixtures.image()
        for flag in ('wrong_read','fail_flush','swapped'):
            memory=Memory(old)
            setattr(memory,flag,True)
            with self.assertRaises(ValueError if flag=='swapped' else tx.Interrupted):
                tx.execute(memory,old,N,'a')
            self.assertEqual(len(memory.operations),0 if flag=='swapped' else 1)
        for before in (fixtures.flip(old,83),fixtures.image((0x1f,0x3a)),old[:-1]):
            for undo in (False,True):
                memory=Memory(before)
                with self.assertRaises(ValueError):
                    tx.execute(memory,old,N,'a',undo=undo)
                self.assertFalse(memory.operations)

    def test_interrupted_reversal_can_resume(self):
        for slot,flags in [('a',(0x17,0x3a)),('b',(0x3a,0x0f))]:
            old=fixtures.image(flags)
            changes=gpt.stages(old,N,slot)
            # Interrupt both possible header writes, then interrupt
            # restoration after each of the two CRC words or inside one.
            for step in (1,3):
                previous, following=changes[step-1],changes[step]
                pos=tx.one_change(previous,following)*B
                for prefix in (18,89,91,92):
                    initial=following[:pos+prefix]+previous[pos+prefix:]
                    if initial==changes[-1]:
                        continue
                    for cut in (17,18,19,20,88,89,90,91):
                        if initial==previous:
                            continue
                        memory=Memory(initial)
                        memory.stop,memory.torn=1,cut
                        with self.assertRaises(tx.Interrupted):
                            tx.execute(memory,old,N,slot,undo=True)
                        memory.stop=0
                        self.assertEqual(tx.execute(memory,old,N,slot,undo=True),old)

    def test_independent_delta_check(self):
        old=fixtures.image()
        for step in range(4):
            for extra in (0, B*3+290, B*6+18, B*10+37):
                changes=gpt.stages(old,N,'a')
                changes[step]=fixtures.flip(changes[step],extra)
                memory=Memory(old)
                with patch.object(tx,'stages',return_value=changes),self.assertRaises(ValueError):
                    tx.execute(memory,old,N,'a')
                self.assertFalse(memory.operations)

    def test_sector_io_boundaries_with_anonymous_memory(self):
        node=SimpleNamespace(blocks=N)
        device=tx.Device(-1,node)
        seen=[]
        def read(fd,buffers,offset):
            assert fd==-1 and len(buffers)==1
            seen.append(offset)
            return len(buffers[0])
        def write(fd,data,offset):
            assert fd==-1 and len(data)==B
            seen.append(offset)
            return len(data)
        # A synthetic descriptor is intercepted before any operating-system I/O.
        with patch.object(os,'preadv',side_effect=read,create=True),patch.object(os,'pwrite',side_effect=write,create=True):
            self.assertEqual(device.windows(),bytes(11*B))
            for index in (6,10,2,1):
                device.write_sector(index,bytes(B))
            self.assertEqual(seen,[0,(N-5)*B,(N-5)*B,(N-1)*B,2*B,B])
            for offset,size in ((1,B),(B,1),(-B,B),(N*B,B),(0,0),(B,B*257)):
                with self.assertRaises(ValueError):
                    device.read(offset,size)
            with self.assertRaises(ValueError):
                device.write_sector(1,bytes(B-1))
        with patch.object(os,'pwrite',return_value=B-1,create=True),self.assertRaises(ValueError):
            device.write_sector(1,bytes(B))


class Evidence(TestCase):
    setUp=fixtures.Workflow.setUp
    save=fixtures.Workflow.save
    save_snapshot=fixtures.Workflow.save_snapshot

    def args(self):
        self.save('before.sgpt',self.backup)
        self.save('boot_a.full',self.a)
        self.save('boot_b.full',self.b)
        self.save('build',fixtures.source_record(False))
        return SimpleNamespace(action='apply',folder=self.folder,desktop=self.folder/'desktop',snapshot=self.folder/'snapshot',
                               manifest=self.folder/'build',original_2a3fb9c=False,expected_sha256=slots.digest(fixtures.IMAGE),
                               expected_commit=fixtures.COMMIT,backup_sha256=slots.digest(self.backup),
                               confirm='mark-successful-a')

    def test_source_and_legacy(self):
        args=self.args()
        values=slots.snapshot(args.snapshot,True)
        build=repair.build_info(args)
        repair.authorized(args,build,values)
        repair.evidence(self.meta,self.window,values,build)
        for key,value in (('source','fastboot boot'),('desktop',1),('slot','b'),('persistent_data',False),
                          ('image_sha256','0'*64),('device_tag','0'*64),('unrecognized','value')):
            self.save('desktop',{**self.record,key:value})
            with self.assertRaises(ValueError):
                repair.authorized(args,build,values)
        args.original_2a3fb9c=True
        legacy=repair.build_info(args)
        with self.assertRaises(ValueError):
            repair.authorized(args,legacy,values)
        args.expected_sha256=slots.boot.OLD_IMAGE
        args.expected_commit=slots.boot.OLD_COMMIT
        self.save('desktop',dict(self.record,sheng_build='legacy-2a3fb9c',
                                   image_sha256=slots.boot.OLD_IMAGE, original_archive_sha256=slots.boot.OLD_ARCHIVE))
        repair.authorized(args,legacy,values)
        with self.assertRaises(ValueError):
            repair.evidence(self.meta,self.window,values,legacy)
        self.assertEqual(legacy['image_bytes'],71995392)
        self.assertNotEqual(legacy['image_sha256'],slots.boot.RC1_IMAGE)

    def test_desktop_observation_does_not_infer_the_boot_source(self):
        self.enterContext(redirect_stdout(StringIO()))
        args=self.args()
        args.original_archive=None
        args.confirmed_desktop_and_data=True
        args.fixed_slot='a'
        args.observed_build=self.record['sheng_build']
        args.out=self.folder/'source.sheng-slot.json'
        for key,bad in (('fixed_slot','b'),('confirmed_desktop_and_data',False),
                        ('observed_build',None),('expected_sha256','0'*64)):
            with patch.object(args,key,bad),self.assertRaises(ValueError):
                slots.desktop_observation(args)
            self.assertFalse(args.out.exists())
        slots.desktop_observation(args)
        self.assertEqual(json.loads(args.out.read_bytes()),self.record)
        args.out=self.folder/'old.sheng-slot.json'
        args.original_archive=self.folder/'dummy.zip'
        args.original_archive.write_bytes(b'dummy data')
        args.observed_build=None
        args.expected_sha256=slots.boot.OLD_IMAGE
        with self.assertRaises(ValueError):
            slots.desktop_observation(args)
        with patch.object(slots.boot,'OLD_ARCHIVE',slots.digest(b'dummy data')):
            slots.desktop_observation(args)
            args.desktop=args.out
            args.original_2a3fb9c=True
            args.expected_commit=slots.boot.OLD_COMMIT
            repair.authorized(args,repair.build_info(args),slots.snapshot(args.snapshot,True))
        self.assertNotIn(fixtures.SERIAL,args.out.read_text())

    def test_bound_getvars(self):
        fields=self.snapshot
        def fake(command,**options):
            self.assertEqual(command[1:4],['-s',fixtures.SERIAL,'getvar'])
            self.assertEqual(len(command),5)
            self.assertIs(options['stdin'],slots.subprocess.DEVNULL)
            key=command[-1]
            return SimpleNamespace(returncode=0,stdout=f'(bootloader) {key}: {fields[key]}\nFinished. Total time: 0.002s\n')
        with patch.object(slots.subprocess,'run',side_effect=fake) as cli:
            raw,values=slots.getvars(fixtures.SERIAL)
            self.assertEqual(cli.call_count,16)
            self.assertEqual(len(raw.splitlines()),15)
            self.assertEqual(values['current-slot'],'a')
            for name in ('other',fixtures.SERIAL.lower()):
                fields['serialno']=name
                with self.assertRaises(ValueError):
                    slots.getvars(fixtures.SERIAL)
        fields['serialno']=fixtures.SERIAL
        def mixed(command,**options):
            result=fake(command,**options)
            if command[-1]=='slot-count':
                result.stdout+='(bootloader) '+extra+'\n'
            return result
        for extra in ('slot-successful:c: yes','unexpected FAILED (remote: bad)','SERIALNO: OTHER',
                      'is-userspace: yes','UNLOCKED: no','fastboot: error: transport'):
            with patch.object(slots.subprocess,'run',side_effect=mixed),self.assertRaises(ValueError):
                slots.getvars(fixtures.SERIAL)

    def rearm_args(self):
        args=self.args()
        args.original_archive=self.folder/'pinned.zip'
        args.original_archive.write_bytes(b'synthetic')
        self.enterContext(patch.object(slots.boot,'OLD_ARCHIVE',slots.digest(b'synthetic')))
        args.original_2a3fb9c=True
        args.expected_sha256=slots.boot.OLD_IMAGE
        args.expected_commit=slots.boot.OLD_COMMIT
        self.save('desktop',dict(self.record,sheng_build='legacy-2a3fb9c',
                                   image_sha256=slots.boot.OLD_IMAGE,original_archive_sha256=slots.boot.OLD_ARCHIVE))
        for s in 'ab':
            self.snapshot['slot-unbootable:'+s]='yes'
            self.snapshot['slot-retry-count:'+s]='0'
        self.save_snapshot()
        args.apply=False
        args.serial=args.attempt=args.confirm=None
        args.unchanged=False
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(StringIO()))
        return args

    def test_only_dual_exhaustion_can_request_rearm(self):
        args=self.rearm_args()
        with patch.object(rearm.subprocess,'run',side_effect=AssertionError('offline plan contacted a device')):
            self.assertEqual(rearm.action(args),0)
            for key,val in [('slot-unbootable:a','no'),('slot-retry-count:b','1'),('slot-successful:a','yes'),
                            ('slot-unbootable:b','no'),('current-slot','b'),('unlocked','no'),('product','other')]:
                self.save_snapshot({key:val})
                with self.assertRaises(ValueError):
                    rearm.action(args)
            self.save_snapshot()
            args.apply=True
            args.attempt=self.folder/'new.sheng-slot.json'
            args.serial=fixtures.SERIAL
            args.unchanged=True
            args.confirm='restore-retries-only-a'
            for key,val in [('confirm','restore-retries-only-b'),('serial','other'),('serial',fixtures.SERIAL.lower()),
                            ('unchanged',False),('attempt',None)]:
                with patch.object(args,key,val), self.assertRaises(ValueError):
                    rearm.action(args)
            self.assertFalse(args.attempt.exists())

    def test_one_command_no_flash_no_reboot_no_blind_retry(self):
        args=self.rearm_args()
        args.apply=True
        args.serial=fixtures.SERIAL
        args.unchanged=True
        args.confirm='restore-retries-only-a'
        binary=str((self.folder/'fake-fastboot').resolve())
        self.enterContext(patch.object(rearm.shutil,'which',return_value=binary))
        for outcome in ('ok','stale','timeout','failure','other-slot','no-change','already-attempted',
                        'no-ack','wrong-ack','transport'):
            fields=self.snapshot.copy()
            local=self.folder/outcome
            local.mkdir()
            args.snapshot=local/'before.txt'
            args.snapshot.write_bytes((self.folder/'snapshot').read_bytes())
            args.attempt=local/'attempt.sheng-slot.json'
            if outcome=='already-attempted':
                args.attempt.write_text('already recorded')
            queries,requests=[],[]
            def command(cmd,**kw):
                self.assertEqual(cmd[:3],[binary,'-s',fixtures.SERIAL])
                self.assertEqual(len(cmd),5)
                self.assertIs(kw.get('stdin'),slots.subprocess.DEVNULL)
                self.assertFalse(kw.get('shell'))
                if cmd[3]=='getvar':
                    queries.append(cmd[4])
                    if outcome=='stale' and len(queries)>16:
                        fields['slot-retry-count:b']='2'
                    return SimpleNamespace(returncode=0,stdout=cmd[4]+': '+fields[cmd[4]]+'\n')
                self.assertEqual(cmd[3:],['set_active','a'])
                self.assertEqual(len(queries),48)
                self.assertTrue(args.attempt.exists())
                requests.append(cmd[3])
                if outcome=='timeout':
                    raise slots.subprocess.TimeoutExpired(cmd,15)
                if outcome!='no-change':
                    fields['slot-unbootable:a']='no'
                    fields['slot-retry-count:a']='7'
                if outcome=='other-slot':
                    fields['slot-retry-count:b']='7'
                ack="Setting current slot to 'a'       OKAY [  0.001s]\nFinished. Total time: 0.001s\n"
                output={'failure':'FAILED','no-ack':'','wrong-ack':ack.replace("'a'","'b'"),
                        'transport':'fastboot: error: wait'}.get(outcome,ack)
                return SimpleNamespace(returncode=0,stdout=output)
            with patch.object(rearm.subprocess,'run',side_effect=command):
                if outcome in ('stale','already-attempted'):
                    with self.assertRaises((ValueError,FileExistsError)):
                        rearm.action(args)
                    self.assertEqual(requests,[])
                else:
                    self.assertEqual(rearm.action(args),0 if outcome=='ok' else 3)
                    self.assertEqual(requests,['set_active'])
                    self.assertNotIn(fixtures.SERIAL,args.attempt.read_text())
                    self.assertTrue(args.attempt.is_file())
                    self.assertTrue(Path(str(args.attempt)+'.readback').is_file())
                    fields=self.snapshot.copy()
                    args.attempt=local/'other.sheng-slot.json'
                    with self.assertRaises(ValueError):
                        rearm.action(args)
                    self.assertEqual(requests,['set_active'])

    def test_neither_same_slot_getvar_nor_rearm_proves_success(self):
        args=self.rearm_args()
        original,slot=rearm.guard(args)
        self.assertEqual(slot,'a')
        for s in 'ab':
            before=dict(original,**{'current-slot':s})
            for count in range(1,8):
                expected={**before,'slot-unbootable:'+s:'no','slot-retry-count:'+s:count}
                rearm.readback(before,expected)
                for key,val in [('slot-successful:'+s,'yes'),('device_tag','x'),('current-slot','b' if s=='a' else 'a')]:
                    with self.assertRaises(ValueError):
                        rearm.readback(before,{**expected,key:val})

    def test_rollback_files_and_payload_guard(self):
        def read(offset,count):
            for key,p in gpt.inspect(self.window,N).items():
                if offset==p.first*B:
                    return (self.a if key=='a' else self.b)[:count]
            raise AssertionError('Unexpected read')
        repair.save_partitions(self.folder,read,self.meta,self.window)
        tx.validate_contents(read,self.meta,self.window)
        with self.assertRaises(FileExistsError):
            repair.save_partitions(self.folder,read,self.meta,self.window)
        for key in ['boot_a_sha256','boot_b_sha256','image_sha256']:
            with self.assertRaises(ValueError):
                tx.validate_contents(read,{**self.meta,key:'f'*64},self.window)

    def test_complete_commit_and_recovery(self):
        self.enterContext(redirect_stdout(StringIO()))
        args=self.args()
        values=slots.snapshot(args.snapshot,True)
        build=repair.build_info(args)
        disk=Memory(self.window)
        def capture(n):
            self.assertEqual(n,self.meta['image_bytes'])
            return self.meta,disk.window
        with patch.object(repair,'check_medium'),patch.object(tx,'binding',return_value={}),\
             patch.object(linux,'capture',side_effect=capture),patch.object(tx,'exclusive',return_value=nullcontext(disk)) as handle:
            for key,bad in (('confirm','mark-successful-b'),('backup_sha256','0'*64)):
                with patch.object(args,key,bad),self.assertRaises(ValueError):
                    repair.commit(args,values,build)
            self.save('boot_b.full',fixtures.flip(self.b,1))
            with self.assertRaises(ValueError):
                repair.commit(args,values,build)
            self.save('boot_b.full',self.b)
            handle.assert_not_called()
            disk.stop=2
            with self.assertRaises(tx.Interrupted):
                repair.commit(args,values,build)
            self.assertFalse((self.folder/'after.sgpt').exists())
            disk.stop=0
            args.action='recover'
            args.confirm='recover-interrupted-a'
            repair.commit(args,values,build)
            self.assertEqual(disk.window,self.window)
            self.assertEqual((self.folder/'restored.sgpt').read_bytes(),self.backup)
            args.action='apply'
            args.confirm='mark-successful-a'
            with self.assertRaises(ValueError):
                repair.commit(args,values,build)
            # A recovered transaction is closed. Prepare fresh synthetic
            # backups, as a later attempt must use a different directory.
            args.folder=self.folder/'second'
            args.folder.mkdir()
            for name in ('before.sgpt','boot_a.full','boot_b.full'):
                (args.folder/name).write_bytes((self.folder/name).read_bytes())
            repair.commit(args,values,build)
            self.assertEqual((args.folder/'after.sgpt').read_bytes(),slots.pack(self.meta,disk.window))
            self.assertEqual(gpt.inspect(disk.window,N)['a'].fields(),(True,False,2))
            with self.assertRaises(ValueError):
                repair.commit(args,values,build)


if __name__=='__main__':
    main(verbosity=2)
