"""Local foreground-only diagnostics for the two approved games. Never touch game memory."""
import csv, datetime as dt, gzip, io, json, os, queue, re, shutil
import subprocess, sys, threading, time, uuid
from contextlib import ExitStack
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from game_platform import ms, foreground, IntelState, plugged
from game_metrics import Counters, FIELDS
from game_policy import CPU_STOP, GPU_STOP

ROOT = Path(os.environ['LOCALAPPDATA']) / 'GU605-GameAssist' / 'records'
MAGIC = 'GU605-FG-V1'
PREFIX = re.compile(r'^\d{8}-\d{6}-\d{6}_(Apex|Genshin)_[a-f0-9]{8}$')
OWN = {'session.json','events.csv','segments.csv','frames.csv.gz','stream.csv','samples.csv',
       'windows.csv','slow_frames.csv','帧分析.txt','诊断结果.txt','慢帧对照.csv',
       'temperature.csv','wakes.csv','phases.csv','游玩分段.txt'}
FHEAD = ('qpc_ms','pid','chain','ms_between_presents','ms_between_displays','pc_latency_ms')
THERM = ('temp_qpc_ms','cpu_c','gpu_c','gpu_w','gpu_pct','gpu_mhz','gpu_thermal_cap','gpu_power_cap',
         'cpu_sample_qpc_ms','temp_source','temp_issue')
MHEAD = ('qpc_ms','local_time','mode','d0_share','wakes','states','pulses','max_pulse_gap_ms',
         'sample_cost_ms',*FIELDS,*THERM)


def when():
    return dt.datetime.now().isoformat(timespec='milliseconds')


def note_issue(reason):
    try:
        ROOT.parent.mkdir(exist_ok=True,parents=True)
        (ROOT.parent/'diagnostic-error.txt').write_text(when()+' '+str(reason)[:300],encoding='utf-8')
    except OSError:
        pass


def known_dirs(root):
    if not root.is_dir():
        return []
    result=[]
    for p in root.iterdir():
        if (not PREFIX.fullmatch(p.name) or p.is_symlink() or p.is_junction() or
                not p.is_dir() or p.resolve().parent!=root.resolve()):
            continue
        try:
            m=p/'session.json'
            if m.is_symlink() or m.stat().st_size>10000:
                continue
            if json.loads(m.read_text(encoding='utf-8')).get('source')==MAGIC:
                result.append(p)
        except Exception:
            continue
    return sorted(result,key=lambda p:p.name,reverse=True)


def prune(root, keep=5):
    # No recursive removal. Only remove our own named files in marked session directories.
    for p in known_dirs(root)[keep:]:
        try:
            entries=list(p.iterdir())
            if any(f.name not in OWN or f.is_symlink() or not f.is_file()
                   or f.resolve().parent!=p.resolve() for f in entries):
                continue
            for f in sorted(entries,key=lambda item:item.name=='session.json'):
                f.unlink()
            p.rmdir()
        except OSError as exc:
            note_issue(exc)


def append(path, row):
    with path.open('a',newline='',encoding='utf-8') as f:
        csv.writer(f).writerow(row)


def stream(folder,pid,start):
    """Native client lives only in this process. Losing the parent closes stdin."""
    stop=threading.Event()
    def parent():
        try:
            os.read(sys.stdin.fileno(),1)
        finally:
            stop.set()
    threading.Thread(target=parent,daemon=True).start()
    count=0
    try:
        from game_presentmon import Reader
        if stop.is_set() or foreground()!=pid or not plugged():
            return 0
        # FrameLight consumes this same stream in memory. Keep the recorder
        # usable if the optional display files have been removed.
        try:
            from game_live import Relay
            live = Relay(pid)
        except (ImportError, OSError):
            from contextlib import nullcontext
            live = nullcontext()
        with live as display, Reader(pid) as reader, ExitStack() as exit_callbacks:
            if display is not None:
                display.bind(reader)
                exit_callbacks.callback(display.delivery, False)
            append(folder/'stream.csv',[ms(),'ready',0])
            path=folder/'frames.csv.gz'
            new=not path.exists() or not path.stat().st_size
            # Commit complete gzip members. A native client failure cannot corrupt
            # previously written chunks and restarts append to the same CSV.
            with path.open('ab') as output:
                fp=io.StringIO(newline='')
                writer=csv.writer(fp)
                def save():
                    if fp.tell():
                        output.write(gzip.compress(fp.getvalue().encode('ascii'),compresslevel=1))
                        output.flush()
                        fp.seek(0)
                        fp.truncate()
                if new:
                    writer.writerow(FHEAD)
                flush=time.monotonic()+2
                heartbeat=time.monotonic()+5
                while not stop.is_set() and foreground()==pid and plugged():
                    batch=list(reader.consume())
                    now=ms()
                    if stop.is_set() or foreground()!=pid or not plugged():
                        break
                    if display is not None:
                        display.feed(batch, now)
                    for row in batch:
                        t,process,_,duration,*_=row
                        if process!=pid or not (start<=t-duration<t<=now):
                            continue
                        writer.writerow(row)
                        count+=1
                        if count==1:
                            append(folder/'stream.csv',[now,'receiving',1])
                    if time.monotonic()>=flush:
                        save()
                        flush=time.monotonic()+2
                    if time.monotonic()>=heartbeat:
                        append(folder/'stream.csv',[now,'frames',count])
                        heartbeat=time.monotonic()+5
                    if len(batch)<256:
                        stop.wait(.065)
                save()
        append(folder/'stream.csv',[ms(),'closed',count])
    except Exception as exc:
        append(folder/'stream.csv',[ms(),'error '+str(exc)[:160],count])
        return 1
    return 0


def recent_count(folder):
    try:
        with (folder/'stream.csv').open('rb') as f:
            f.seek(max(0,f.seek(0,2)-512))
            last=f.read().decode('utf-8',errors='ignore').splitlines()[-1]
        _,state,count=last.rsplit(',',2)
        if state in ('frames','receiving'):
            return int(count)
    except (OSError,IndexError,ValueError):
        pass
    return 0


def start_stream(folder,pid,start):
    py=Path(sys.executable).with_name('python.exe')
    return subprocess.Popen([str(py),'-I','-S','-B','-X','utf8',str(Path(__file__).resolve()),
                            '--frames',str(folder),str(pid),str(start)],
                            creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=HERE)


def stop_stream(proc):
    if not proc:
        return
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=1.6)
    except subprocess.TimeoutExpired:
        # Only the frame-reader subprocess owned by this module.
        proc.terminate()
        proc.wait(timeout=1)


class Run:
    """One game process is one session. A focus change is just a segment boundary."""
    def __init__(self,pid,game,root=None,game_started_epoch=None):
        root=root or ROOT
        root.mkdir(parents=True,exist_ok=True)
        if shutil.disk_usage(root).free<512*1024**2:
            raise RuntimeError('本地可用空间较少，暂不记录。')
        self.pid,self.game=pid,game
        name=dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f_')
        self.folder=root/(name+('Apex' if game=='Apex' else 'Genshin')+'_'+uuid.uuid4().hex[:8])
        self.folder.mkdir()
        meta={'source':MAGIC,'pid':pid,'game':game,'local_start':when(),'qpc_ms':ms(),
              'period_ms':200,'version':3,'game_started_epoch':game_started_epoch or time.time(),
              'frames':'Intel PresentMon 2.5.1 IGS','gpu':'NVML','cpu':'Windows PDH',
              'cpu_temperature':None,'igpu_microtasks':False,'frameview_client':False,
              'inactive_temperature_limits_c':{'cpu':CPU_STOP,'gpu':GPU_STOP}}
        (self.folder/'session.json').write_text(json.dumps(meta,ensure_ascii=False),encoding='utf-8')
        append(self.folder/'events.csv',['qpc_ms','local_time','mode','reason'])
        append(self.folder/'segments.csv',['start_qpc_ms','end_qpc_ms'])
        append(self.folder/'samples.csv',MHEAD)
        append(self.folder/'temperature.csv',THERM)
        append(self.folder/'stream.csv',['qpc_ms','state','frame_rows'])
        append(self.folder/'wakes.csv',['qpc_ms','segment'])
        self.mode='基线测量'
        self.enabled=threading.Event()
        self.stop=threading.Event()
        self.queue=queue.SimpleQueue()
        self.message='等待前台采样'
        self.thread=threading.Thread(target=self._loop,daemon=True)
        self.thread.start()

    def health(self):
        return self.message if self.thread.is_alive() else '记录已中断，请查看本地诊断日志'

    def finish(self,reason):
        self.queue.put((ms(),when(),'结束',reason))
        self.stop.set()

    def _events(self):
        while not self.queue.empty():
            append(self.folder/'events.csv',self.queue.get())

    def active(self):
        return self.enabled.is_set() and not self.stop.is_set() and foreground()==self.pid and plugged()

    def _loop(self):
        self.spans=[]
        try:
            prune(self.folder.parent)
            while not self.stop.is_set():
                self._events()
                if self.active():
                    self._segment()
                else:
                    self.stop.wait(.18)
        except Exception as exc:
            note_issue(exc)
            self.queue.put((ms(),when(),'记录异常',str(exc)[:220]))
        finally:
            try:
                self._events()
                if self.spans:
                    self._report()
                else:
                    (self.folder/'诊断结果.txt').write_text('没有可用前台采样，请检查 events.csv。',encoding='utf-8-sig')
            except Exception as exc:
                note_issue(exc)

    def _segment(self):
        from game_thermal import Monitor
        begin=end=ms()
        proc=stats=sensor=None
        monitor=Monitor()
        self.message='正在连接 Intel PresentMon'
        try:
            append(self.folder/'events.csv',[begin,when(),'前台开始','插电，核显微任务关闭'])
            try:
                sensor=IntelState()
            except Exception as exc:
                append(self.folder/'events.csv',[ms(),when(),'核显状态缺测',str(exc)[:120]])
            try:
                stats=Counters(self.pid)
            except Exception as exc:
                append(self.folder/'events.csv',[ms(),when(),'计数器缺测',str(exc)[:120]])
            next_sample=next_flush=begin+200
            space_check=begin+15000
            attempts=retry=next_health=last_progress=last_frames=0
            prev=None
            d0=wakes=n=0
            current_temp=()
            with (self.folder/'samples.csv').open('a',encoding='utf-8',newline='') as fp, \
                 (self.folder/'temperature.csv').open('a',encoding='utf-8',newline='') as tf, \
                 (self.folder/'wakes.csv').open('a',encoding='utf-8',newline='') as wf:
                writer,tw,ww=map(csv.writer,(fp,tf,wf))
                while self.active():
                    end=ms()
                    if proc is not None and proc.poll() is not None:
                        append(self.folder/'stream.csv',[end,'exit '+str(proc.returncode),0])
                        stop_stream(proc)
                        proc=None
                        self.message='逐帧连接中断，硬件仍在采样'
                    if proc is None and attempts<3 and end>=retry:
                        attempts+=1
                        retry=end+5000*attempts
                        try:
                            append(self.folder/'stream.csv',[end,'connecting',0])
                            proc=start_stream(self.folder,self.pid,end)
                            next_health=end+1500
                            last_progress=end
                            last_frames=0
                        except Exception as exc:
                            append(self.folder/'stream.csv',[ms(),'error '+str(exc)[:120],0])
                            self.message='逐帧启动失败，硬件仍在采样'
                    if proc is not None and end>=next_health:
                        next_health=end+2000
                        # Do not treat an open connection as proof that frames arrived.
                        count=recent_count(self.folder)
                        if count>last_frames:
                            last_progress=end
                            last_frames=count
                            self.message='已收到 PresentMon 逐帧数据，正在记录基线'
                        if end-last_progress>15000:
                            self.message='近期未收到帧，硬件仍在采样'
                        if end-last_progress>35000 and attempts<3:
                            append(self.folder/'stream.csv',[end,'retry_no_frames',last_frames])
                            stop_stream(proc)
                            proc=None
                    if sensor is not None:
                        try:
                            state=sensor.read()
                        except Exception as exc:
                            append(self.folder/'events.csv',[ms(),when(),'核显读取中断',str(exc)[:120]])
                            sensor=None
                        else:
                            d0+=state==0
                            if prev==3 and state==0:
                                wakes+=1
                                ww.writerow([ms(),len(self.spans)+1])
                            n+=1
                            prev=state
                    if end>=next_sample:
                        t0=ms()
                        try:
                            data=stats.sample() if stats else (None,)*len(FIELDS)
                        except Exception as exc:
                            append(self.folder/'events.csv',[ms(),when(),'计数器中断',str(exc)[:120]])
                            stats.close()
                            stats=None
                            data=(None,)*len(FIELDS)
                        t1=ms()
                        sample=monitor.poll()
                        if not self.active():
                            break
                        if not current_temp or current_temp[0]!=round(sample.at*1000,3):
                            current_temp=(round(sample.at*1000,3),None,sample.gpu,
                                          *(sample.extra.get(k) for k in THERM[3:8]),
                                          None,sample.source,sample.issue)
                            tw.writerow(current_temp)
                        writer.writerow([round((t1+t0)/2,3),when(),self.mode,
                                         round(d0/n,3) if n else None,wakes if n else None,n,
                                         0,0,round(t1-t0,3),*data,*current_temp])
                        d0=wakes=n=0
                        next_sample=max(next_sample+200,t1+40)
                        if end>=next_flush:
                            fp.flush()
                            tf.flush()
                            wf.flush()
                            next_flush=end+2000
                        if end>=space_check:
                            if shutil.disk_usage(self.folder).free<512*1024**2:
                                raise OSError('可用磁盘空间较少，记录已暂停。')
                            space_check=end+15000
                    self.stop.wait(max(.002,min(.018,(next_sample-ms())/1000)))
        finally:
            monitor.close()
            if stats is not None:
                stats.close()
            stop_stream(proc)
            self.message='等待前台采样'
            if end>begin:
                self.spans.append((begin,end))
                append(self.folder/'segments.csv',[begin,end])
            append(self.folder/'events.csv',[end,when(),'前台结束','切出、断电或结束'])

    def _report(self):
        from frame_summary import summarize
        folder=self.folder
        lines=[self.game+'  ·  FrameLog 游戏性能记录', '']
        try:
            title=summarize(folder,self.game,folder/'frames.csv.gz',self.spans)
            try:
                from game_phases import report
                lines.append(report(folder))
            except Exception as exc:
                lines+=['游玩分段不可用，原因 '+str(exc)[:130],'全前台含启动与加载',title]
        except Exception as exc:
            lines.append('帧统计不可用，原因 '+str(exc)[:140])
        lines+=['','记录事件']
        with (folder/'events.csv').open(encoding='utf-8',newline='') as events:
            for e in csv.DictReader(events):
                if e['mode'] not in ('前台开始','前台结束') and len(lines)<120:
                    lines.append(f"  {e['local_time'][11:]}  {e['mode']}  {e['reason']}")
        slow=[]
        if (folder/'slow_frames.csv').exists():
            with (folder/'slow_frames.csv').open(encoding='utf-8-sig',newline='') as f:
                slow=list(csv.DictReader(f))
        # A streaming join keeps RAM bounded even for a long session.
        best=[(float('inf'),None) for _ in slow]
        res={}
        max_temp={}
        fv_known=fv_present=0
        j=0
        with (folder/'samples.csv').open(encoding='utf-8',newline='') as fp:
            for r in csv.DictReader(fp):
                if r['fv_processes']:
                    fv_known+=1
                    fv_present+=int(r['fv_processes'])>0
                a=res.setdefault(r['mode'],[0,0,0,0,0])
                a[0]+=1
                a[1]+=int(r['pulses'])
                a[2]+=int(r['states'])
                a[3]+=int(r['states'])*float(r['d0_share'] or 0)
                a[4]+=int(r['wakes'] or 0)
                for key in ('cpu_c','gpu_c'):
                    if r[key]:
                        max_temp[key]=max(max_temp.get(key,0),float(r[key]))
                t=float(r['qpc_ms'])
                while j<len(slow) and t>float(slow[j]['qpc_ms'])+300:
                    j+=1
                for i in range(j,len(slow)):
                    st=slow[i]
                    delta=t-(float(st['qpc_ms'])+float(st['start_qpc_ms']))/2
                    if delta<-300 and float(st['qpc_ms'])>t+300:
                        break
                    lo,hi=self.spans[int(st['segment'])-1]
                    if lo<=t<=hi and abs(delta)<=300 and abs(delta)<abs(best[i][0]):
                        best[i]=delta,r
        lines+=['','核显状态与外部监控']
        for name,(n,pulses,nstate,on,wake) in res.items():
            ratio=f'{on/nstate:.1%}' if nstate else '缺测'
            observed=f'{wake} 次' if nstate else '缺测'
            lines.append(f'  硬件采样 {n} 次，核显 D0 占比 {ratio}，观察到 D3 转 D0 共 {observed}。')
        if fv_known:
            lines.append(f'  在 {fv_known} 个有效进程样本中，{fv_present} 个发现外部 FvContainer 进程。')
        else:
            lines.append('  外部进程状态缺测。')
        prev_seg=prev_t=None
        intervals=[]
        with (folder/'wakes.csv').open(encoding='utf-8',newline='') as f:
            for wake_row in csv.DictReader(f):
                t=float(wake_row['qpc_ms'])
                segment=wake_row['segment']
                if prev_seg==segment:
                    intervals.append(t-prev_t)
                prev_seg,prev_t=segment,t
        if intervals:
            import statistics
            matched=sum(450<=gap<=650 for gap in intervals)
            lines.append(f'  同段相邻唤醒间隔中位数 {statistics.median(intervals):.1f} 毫秒，'
                         f'其中 {matched}/{len(intervals)} 个在 450～650 毫秒。')
        lines+=['','CPU 包温缺测。此模式不调用 FrameView，核显微任务始终关闭。']
        if 'gpu_c' in max_temp:
            lines.append(f"独显最高采样温度 {max_temp['gpu_c']:g}℃。")
        else:
            lines.append('独显温度缺测。')
        with (folder/'stream.csv').open(encoding='utf-8',newline='') as fp:
            problems=[r['state'] for r in csv.DictReader(fp) if r['state'].startswith(('error','retry_'))]
        if problems:
            lines.append('逐帧采集提示，详见 stream.csv。'+' / '.join(problems[-3:]))
        if slow:
            fields=[*slow[0],'sample_delta_ms',*('sample_'+k for k in MHEAD)]
            with (folder/'慢帧对照.csv').open('w',encoding='utf-8-sig',newline='') as fp:
                writer=csv.writer(fp)
                writer.writerow(fields)
                for frame,(dt_ms,row) in zip(slow,best):
                    writer.writerow([*frame.values(),round(dt_ms,2) if row else None,
                                     *(row[k] if row else None for k in MHEAD)])
            lines+=['','全前台最慢的五个呈现间隔及附近的硬件读数（包含启动、加载）']
            for i in sorted(range(len(slow)),key=lambda i:int(slow[i]['rank']))[:5]:
                r=best[i][1]
                desc='硬件缺测' if not r else (
                    f"{r['mode']}  CPU {r['cpu_w'] or '—'}W  P核 {r['p_mhz'] or '—'}MHz  System {r['system_pct'] or '—'}%")
                lines.append(f"  第 {float(slow[i]['elapsed_s']):.2f} 秒  {float(slow[i]['ms_between_presents']):.2f} ms   "+desc)
        lines+=['','仅记录游戏插电且在前台的时间。切出或拔电后中断，切回继续，游戏进程退出后汇总。',
                '仅在采样点读取核显电源状态，可能漏掉很短的变化。wakes.csv 记录观察到唤醒的时间，不能确定唤醒来源。',
                'CPU 约每 200 毫秒采样，P 核频率按忙碌时间加权。p_limit_flags 是 Windows 性能限制标志的按位或值。',
                '独显数据来自 NVML。CPU 包温和帧延迟留空。慢帧对照.csv 采用同段距帧中点最近且不超过 300 毫秒的样本。',
                'frameview_cycles 与 overlay_cycles 仅为 Windows 进程 CPU 周期增量。外部进程出现不代表它引起了卡顿。',
                '逐帧来自 Intel PresentMon。切换前后台时缓冲的尾帧可能缺失。统计以覆盖率为准，缺口不计作慢帧。']
        (folder/'诊断结果.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8-sig')


if __name__=='__main__' and len(sys.argv)==5 and sys.argv[1]=='--frames':
    raise SystemExit(stream(Path(sys.argv[2]),int(sys.argv[3]),float(sys.argv[4])))
