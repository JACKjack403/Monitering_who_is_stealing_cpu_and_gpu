"""Virtual game/clock, no real GPU jobs, sensors or settings."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import game_assist as ga
from game_policy import Gate, WakeDetector
from game_thermal import Snapshot


def snap(t, cpu=78, gpu=69):
    return Snapshot(t, cpu, gpu, {}, t)


class Protection(unittest.TestCase):
    def test_stop_even_at_exact_threshold(self):
        for temp in ((92, 67), (70, 82), (96, 67), (70, None), (None, 70)):
            g = Gate()
            self.assertEqual(g.decide(1, snap(1, *temp), True, '', False)[0],'保护暂停')
            self.assertEqual(g.trips, 1)
            for i in range(2,31):
                self.assertNotEqual(g.decide(i,snap(i),False,'', True)[0],'可启动')
            self.assertEqual(g.decide(31,snap(31),False,'',True)[0],'可启动')

    def test_no_cached_read_or_resume_limit_bypass(self):
        g=Gate()
        self.assertEqual(g.decide(4,snap(2),True,'',False)[0], '保护暂停')
        for j in range(2):
            g.pause()
            g.decide(70+45*j,snap(70+45*j,92),True,'',False)
        self.assertTrue(g.locked)
        g.pause()
        self.assertEqual(g.decide(500,snap(500),False,'',True)[0], '保护锁定')

    def test_continuous_cooling_and_wake_required(self):
        g=Gate()
        for i in range(20):
            self.assertNotEqual(g.decide(i,snap(i,87 if i==9 else 78),False,'',i<19)[0],'可启动')
        self.assertEqual(g.decide(20,snap(20),False,'',True)[0],'可启动')
        g.pause()
        self.assertNotEqual(g.decide(60,snap(60),False,'',True)[0],'可启动')

    def test_wake_detector(self):
        d=WakeDetector()
        for k in range(4):
            d.update(k*.55,3)
            self.assertEqual(d.update(k*.55+.1,0), k==3)
        self.assertFalse(d.update(4,0))

    def test_second_peak_extends_rest_without_burning_a_retry(self):
        g=Gate()
        g.decide(1,snap(1,92),True,'',False)
        g.decide(26,snap(26,93),False,'',False)
        for i in range(27,56):
            self.assertNotEqual(g.decide(i,snap(i),False,'',True)[0],'可启动')
        self.assertEqual(g.decide(56,snap(56),False,'',True)[0],'可启动')
        self.assertEqual(g.trips,1)


class SessionTest(unittest.TestCase):
    def test_front_and_background(self):
        import threading
        for name in ('Apex','原神'):
            enabled=threading.Event()
            events=[]
            rec=SimpleNamespace(enabled=enabled,health=lambda:'测量中')
            front=[1]
            def wait(ms):
                if ms:
                    events.append(enabled.is_set())
                    front[0]=0
                return False
            with patch.multiple(ga,FOCUS=lambda:front[0],plugged=lambda:True,
                                status=lambda s:None,process_start=lambda _:0,
                                games=lambda:{1:'game'},RECORD=SimpleNamespace(is_file=lambda:False)):
                s=ga.Session(1,name)
                self.assertIsNone(s.rec)
                s.rec=rec
                ga.manage(s,wait,lambda *_:None)
                self.assertFalse(enabled.is_set())
                self.assertEqual(events,[True])

    def test_process_filters(self):
        self.assertEqual({name for name,label in ga.GAMES.items() if label=='原神'},
                         {'yuanshen.exe','genshinimpact.exe'})
        for n in ('r5apex.exe','r5apex_dx11.exe','r5apex_dx12.exe'):
            self.assertEqual(ga.GAMES[n],'Apex')
        self.assertNotIn('launcher.exe',ga.GAMES)

    def test_no_legacy_import(self):
        import subprocess,sys
        code = ("import sys,os;sys.path.insert(0,os.getcwd());"
                "import game_assist,game_diagnostics,game_thermal,game_presentmon;"
                "assert not set(sys.modules).intersection({'thermals','igpu_check','capture','workers'});"
                "assert not hasattr(game_assist,'IntelBuffer')")
        subprocess.run([sys.executable,'-I','-S','-B','-c',code],cwd=ga.HERE,check=True)

    def test_recording_gates(self):
        import threading
        import game_diagnostics as dg
        run=object.__new__(dg.Run)
        run.enabled=threading.Event()
        run.stop=threading.Event()
        run.pid=9
        with patch.object(dg,'plugged',return_value=True) as power,patch.object(dg,'foreground',return_value=9) as fg:
            self.assertFalse(run.active())
            run.enabled.set()
            self.assertTrue(run.active())
            power.return_value=False
            self.assertFalse(run.active())
            power.return_value=True
            fg.return_value=1
            self.assertFalse(run.active())
            fg.return_value=9
            run.stop.set()
            self.assertFalse(run.active())

if __name__=='__main__':
    unittest.main()
