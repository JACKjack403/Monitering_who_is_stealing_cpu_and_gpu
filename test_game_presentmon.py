"""Offline Intel frame layout, retention and reporting tests. No GPU access."""
import ctypes as c
import csv
import gzip
import json
from pathlib import Path
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import game_presentmon as pm
import game_diagnostics as dg


class FrameTests(unittest.TestCase):
    def reader(self, rows):
        def consume(query,pid,buf,count):
            for i, (t,chain,d,display) in enumerate(rows):
                struct.pack_into('<QQdd',buf,i*40,t,chain,display,d)
            c.cast(count,c.POINTER(pm.U))[0]=len(rows)
            return 0
        r=object.__new__(pm.Reader)
        r.query,r.pid,r.scale=1,123,0.0001
        r.lib=SimpleNamespace(pmConsumeFrames=consume)
        r.stride=40
        r.offsets=(8,0,24,16)
        r.buf=c.create_string_buffer(pm.CAPACITY*40)
        return r

    def test_qpc_and_variable_offsets(self):
        reader=self.reader([(12345678,112,16.672,float('nan')),(0,112,20,20),
                            (12545678,112,float('nan'),16)])
        self.assertEqual(list(reader.consume()),[(1234.5678,123,'0x70',16.672,None,None)])

    def test_failure_does_not_switch_to_legacy_provider(self):
        reader=self.reader([])
        reader.lib.pmConsumeFrames=lambda *_:20
        with self.assertRaisesRegex(RuntimeError,'consume'):
            list(reader.consume())

    def test_stops_and_releases_on_error(self):
        calls=[]
        def connect(ref,pipe):
            ref._obj.value=88
            return 0
        m=SimpleNamespace(pmOpenSessionWithPipe=connect,pmStartTrackingProcess=lambda *_:0,
                          pmRegisterFrameQuery=lambda *_:21,
                          pmStopTrackingProcess=lambda *_:calls.append('stop'),
                          pmCloseSession=lambda *_:calls.append('close'))
        with patch.object(pm,'library',return_value=m), self.assertRaises(RuntimeError):
            with pm.Reader(12):
                self.fail('registration was expected to fail')
        self.assertEqual(calls,['stop','close'])

    def test_frame_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            self.assertEqual(dg.recent_count(folder),0)
            for label,n in [('connecting',0),('ready',0),('receiving',1),('frames',108)]:
                dg.append(folder/'stream.csv',[100,label,n])
                self.assertEqual(dg.recent_count(folder),n)

    def test_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for i in range(7):
                p=root/f'20261217-22300{i}-000000_Apex_deadbeef'
                p.mkdir()
                (p/'session.json').write_text(json.dumps({'source':dg.MAGIC}))
                (p/'wakes.csv').touch()
            other=(root/'my-record')
            other.mkdir()
            dg.prune(root)
            self.assertEqual(len(dg.known_dirs(root)),5)
            self.assertTrue(other.is_dir())

    def test_main_chain_and_complete_gzip_blocks(self):
        import frame_summary
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            path=folder/'frames.csv.gz'
            with gzip.open(path,'wt',newline='') as f:
                w=csv.writer(f)
                w.writerow(dg.FHEAD)
                w.writerow([150,123,'0x0',50,None,None])
            with gzip.open(path,'at',newline='') as f:
                w=csv.writer(f)
                for t in (170,190,210):
                    w.writerow([t,123,'0x33',20,20,None])
            frame_summary.summarize(folder,'Apex',path,[(100,250)])
            with (folder/'windows.csv').open(encoding='utf-8-sig') as f:
                window=next(csv.DictReader(f))
                self.assertEqual(int(window['frames']),3)
                self.assertEqual(float(window['fps']),50)

