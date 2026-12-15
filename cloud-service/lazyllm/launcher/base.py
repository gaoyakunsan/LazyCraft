import os
import re
import time
import uuid
import copy
import psutil
import random
import threading
import subprocess
import multiprocessing
from enum import Enum
from datetime import datetime
from collections import defaultdict

import lazyllm
from lazyllm.common import RecentQueue as Queue
from lazyllm import LazyLLMRegisterMetaClass, LazyLLMCMD, final, LOG


class Status(Enum):
    TBSubmitted = 0,
    InQueue = 1
    Running = 2,
    Pending = 3,
    Done = 100,
    Cancelled = 101,  # TODO(wangzhihong): support cancel job
    Failed = 102,


class LazyLLMLaunchersBase(object, metaclass=LazyLLMRegisterMetaClass):
    Status = Status

    def __init__(self) -> None:
        self._id = str(uuid.uuid4().hex)

    def makejob(self, cmd):
        raise NotImplementedError

    def launch(self, *args, **kw):
        raise NotImplementedError

    def cleanup(self):
        for k, v in self.all_processes[self._id]:
            v.stop()
            LOG.info(f'killed job:{k}')
        self.all_processes.pop(self._id)
        self.wait()

    @property
    def status(self):
        if len(self.all_processes[self._id]) == 1:
            return self.all_processes[self._id][0][1].status
        elif len(self.all_processes[self._id]) == 0:
            return Status.Cancelled
        raise RuntimeError('More than one tasks are found in one launcher!')

    @property
    def log_path(self):
        if len(self.all_processes[self._id]) == 1:
            return self.all_processes[self._id][0][1].log_path
        elif len(self.all_processes[self._id]) == 0:
            return None
        raise RuntimeError('More than one tasks are found in one launcher!')

    def wait(self):
        for _, v in self.all_processes[self._id]:
            v.wait()

    def clone(self):
        new = copy.deepcopy(self)
        new._id = str(uuid.uuid4().hex)
        return new


lazyllm.launchers['Status'] = Status

lazyllm.config.add('launcher', str, 'empty', 'DEFAULT_LAUNCHER',
                   description='The default remote launcher to use if no launcher is specified.')
lazyllm.config.add('cuda_visible', bool, False, 'CUDA_VISIBLE',
                   description='Whether to set the CUDA_VISIBLE_DEVICES environment variable.')


# store cmd, return message and command output.
# LazyLLMCMD's post_function can get message form this class.
class Job(object):
    def __init__(self, cmd, launcher, *, sync=True):
        assert isinstance(cmd, LazyLLMCMD)
        self._origin_cmd = cmd
        self.sync = sync
        self._launcher = launcher
        self.queue, self.jobid, self.ip, self.ps = Queue(), None, None, None
        self.output_hooks = []

    def _set_return_value(self):
        cmd = getattr(self, '_fixed_cmd', None)
        if cmd and callable(cmd.return_value):
            self.return_value = cmd.return_value(self)
        elif cmd and cmd.return_value:
            self.return_value = cmd.return_value
        else:
            self.return_value = self

    def get_executable_cmd(self, *, fixed=False):
        if fixed and hasattr(self, '_fixed_cmd'):
            LOG.info('Command is fixed!')
            return self._fixed_cmd
        cmd = self._origin_cmd
        if callable(cmd.cmd):
            cmd = cmd.with_cmd(cmd.cmd())
        self._fixed_cmd = cmd.with_cmd(self._wrap_cmd(cmd.cmd))
        return self._fixed_cmd

    # interfaces
    def stop(self): raise NotImplementedError
    @property
    def status(self): raise NotImplementedError
    def wait(self): pass
    def _wrap_cmd(self, cmd): return cmd

    def _start(self, *, fixed):
        cmd = self.get_executable_cmd(fixed=fixed)
        LOG.info(f'Command: {cmd}')
        if lazyllm.config['mode'] == lazyllm.Mode.Display: return
        self.ps = subprocess.Popen(cmd.cmd, shell=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT)
        self._get_jobid()
        self._enqueue_subprocess_output(hooks=self.output_hooks)

        if self.sync:
            self.ps.wait()
        else:
            procs = self._launcher.all_processes[self._launcher._id]
            entry = (self.jobid, self)
            for i, e in enumerate(procs):
                if e[1] is self:
                    procs[i] = entry  # 同一 Job 重启:替换而非追加,避免 launcher.status 抛 RuntimeError 导致状态轮询 500
                    break
            else:
                procs.append(entry)
            n = 0
            while self.status in (Status.TBSubmitted, Status.InQueue, Status.Pending):
                time.sleep(2)
                n += 1
                if n > 1800:  # 3600s
                    self._launcher.all_processes[self._launcher._id].pop()
                    LOG.error('Launch failed: No computing resources are available.')
                    break

    def _wait_processes_exit(self, timeout=30):
        # SIGKILL 后 NPU HBM 显存由驱动异步回收,固定 sleep(2) 不够,
        # 会导致下一次启动 NPU OOM。轮询等进程树退出后再额外等 3s。
        if not self.ps:
            return
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                proc = psutil.Process(self.ps.pid)
                st = proc.status()
                # 僵尸/已死进程按"已退出"处理,否则 is_running() 会对僵尸误判存活、白等 30s
                alive = st not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD) and \
                    (bool(proc.children(recursive=True)) or proc.is_running())
            except psutil.NoSuchProcess:
                alive = False
            if not alive:
                time.sleep(3)
                return
            time.sleep(1)
        LOG.warning('stop() processes still alive after %ss, continue anyway.' % timeout)

    def restart(self, *, fixed=False):
        was_stopped = getattr(self, '_stopped', False)
        self.stop()
        self._wait_processes_exit()
        # stop() 会置位取消标记;自身重启属于正常流程,不视为外部取消
        self._stopped = was_stopped
        self._start(fixed=fixed)

    def start(self, *, restart=3, fixed=False):
        self._start(fixed=fixed)
        if not (lazyllm.config['mode'] == lazyllm.Mode.Display or self._fixed_cmd.checkf(self)):
            if restart > 0:
                for ii in range(restart):
                    if getattr(self, '_stopped', False):
                        # 作业已被外部取消(cancel/stop),部署线程不得再重启,
                        # 否则会拉起无人管理的僵尸实例与后续部署抢卡互殴
                        LOG.warning('Job cancelled externally, stop retrying.')
                        return
                    LOG.warning(f'Job failed, restarting... ({ii + 1}/{restart})')
                    self.restart(fixed=fixed)
                    if self._fixed_cmd.checkf(self): break
                else:
                    detail = self.queue.get_recent(join='\n', join_prefix=' Last logs:\n')
                    raise RuntimeError(f'Job failed after retrying {restart} times.{detail}')
            else:
                detail = self.queue.get_recent(join='\n', join_prefix=' Last logs:\n')
                raise RuntimeError(f'Job failed without retries.{detail}')
        self._set_return_value()

    def _enqueue_subprocess_output(self, hooks=None):
        self.output_thread_event = threading.Event()

        def impl(out, queue):
            for line in iter(out.readline, b''):
                try:
                    line = line.decode('utf-8')
                except Exception:
                    try:
                        line = line.decode('gb2312')
                    except Exception:
                        pass
                if isinstance(line, str):
                    queue.put(line)
                    if hooks:
                        hooks(line) if callable(hooks) else [hook(line) for hook in hooks]
                LOG.info(f'{line.lstrip("INFO:").rstrip()}', jobid=self.jobid, name='launcher')
                if self.output_thread_event.is_set():
                    break
            out.close()
        self.output_thread = threading.Thread(target=impl, args=(self.ps.stdout, self.queue))
        self.output_thread.daemon = True
        self.output_thread.start()

    def _generate_name(self):
        now = datetime.now()
        return str(hex(hash(now.strftime('%S%M') + str(random.randint(3, 2000)))))[2:10]

    def __deepcopy__(self, memo=None):
        raise RuntimeError('Cannot copy Job object')

    @property
    def log_path(self):
        match = re.search(r'tee\s+([^\s]+\.log)', self._origin_cmd.cmd)
        if match:
            return match.group(1)
        return None


@final
class EmptyLauncher(LazyLLMLaunchersBase):
    all_processes = defaultdict(list)

    @final
    class Job(Job):
        def __init__(self, cmd, launcher, *, sync=True):
            super(__class__, self).__init__(cmd, launcher, sync=sync)

        def _wrap_cmd(self, cmd):
            if self._launcher.ngpus == 0:
                return cmd
            gpus = self._launcher._get_idle_gpus()
            if gpus:
                if self._launcher.ngpus is None:
                    selected = gpus[:1]
                elif self._launcher.ngpus <= len(gpus):
                    selected = gpus[:self._launcher.ngpus]
                else:
                    error_info = (f'Not enough GPUs available. Requested {self._launcher.ngpus} GPUs, '
                                  f'but only {len(gpus)} are available.')
                    LOG.error(error_info)
                    raise error_info
                # Ascend 驱动要求 ASCEND_RT_VISIBLE_DEVICES 卡号升序,
                # 按空闲显存排序选出的卡号可能是降序(如 [1, 0]),必须先排序
                selected = sorted(selected)
                if self._is_npu():
                    # Ascend: 不受 cuda_visible 开关限制,始终绑定空闲卡,
                    # 避免 vllm-ascend 默认抓 0/1 卡撞上已运行实例。
                    empty_cmd = 'export ASCEND_RT_VISIBLE_DEVICES=' + \
                                ','.join([str(n) for n in selected]) + ' && '
                elif lazyllm.config['cuda_visible']:
                    if self._launcher.ngpus is None:
                        empty_cmd = f'export CUDA_VISIBLE_DEVICES={selected[0]} && '
                    else:
                        empty_cmd = 'export CUDA_VISIBLE_DEVICES=' + \
                                    ','.join([str(n) for n in selected]) + ' && '
                else:
                    empty_cmd = ''
            else:
                empty_cmd = ''
            return empty_cmd + cmd

        def _is_npu(self):
            try:
                subprocess.check_output(['npu-smi', 'info'])
                return True
            except Exception:
                return False

        def stop(self):
            self._stopped = True  # 外部取消标记:start() 的重试循环据此停止复活作业
            if self.ps:
                try:
                    parent = psutil.Process(self.ps.pid)
                    for child in parent.children(recursive=True):
                        child.kill()
                    parent.kill()
                except psutil.NoSuchProcess:
                    LOG.warning(f'Process with PID {self.ps.pid} does not exist.')
                except psutil.AccessDenied:
                    LOG.warning(f'Permission denied when trying to kill process with PID {self.ps.pid}.')
                except Exception as e:
                    LOG.warning(f'An error occurred: {e}')

        @property
        def status(self):
            return_code = self.ps.poll()
            if return_code is None: job_status = Status.Running
            elif return_code == 0: job_status = Status.Done
            else: job_status = Status.Failed
            return job_status

        def _get_jobid(self):
            self.jobid = self.ps.pid if self.ps else None

        def get_jobip(self):
            return '127.0.0.1'

        def wait(self):
            if self.ps:
                self.ps.wait()

    def __init__(self, subprocess=False, ngpus=None, sync=True, **kwargs):
        super().__init__()
        self.subprocess = subprocess
        self.sync = sync
        self.ngpus = ngpus

    def makejob(self, cmd):
        return EmptyLauncher.Job(cmd, launcher=self, sync=self.sync)

    def launch(self, f, *args, **kw):
        if isinstance(f, EmptyLauncher.Job):
            f.start()
            return f.return_value
        elif callable(f):
            if not self.subprocess:
                return f(*args, **kw)
            else:
                LOG.info('Async execution of callable object is not supported currently.')
                p = multiprocessing.Process(target=f, args=args, kwargs=kw)
                p.start()
                p.join()
        else:
            raise RuntimeError('Invalid cmd given, please check the return value of cmd.')

    def _get_idle_gpus(self):
        gpu_info = []
        try:
            order_list = subprocess.check_output(
                ['nvidia-smi', '--query-gpu=index,memory.free', '--format=csv,noheader,nounits'],
                encoding='utf-8'
            )
            for line in order_list.strip().split('\n'):
                index, memory_free = line.split(', ')
                gpu_info.append((int(index), int(memory_free)))
        except Exception:
            # Ascend NPU: 解析 npu-smi info,取每卡 HBM 空闲量。
            # 每张卡占两行:概要行 "| 1     910B4 | ..."(首列是卡号),
            # 芯片行 "| 0 | 0000:46:00.0 | 0 0 / 0 29878/ 32768 |"
            # (芯片行首列是 chip ID,恒为 0,卡号需从上一行概要行继承;
            #  芯片行末尾 pairs[-1] 为 HBM used/total)
            try:
                order_list = subprocess.check_output(['npu-smi', 'info'], encoding='utf-8')
                npu_index = None
                for line in order_list.splitlines():
                    cells = [c.strip() for c in line.split('|')]
                    if len(cells) < 4:
                        continue
                    head = re.match(r'(\d+)\s+\S', cells[1] or '')
                    if head:
                        npu_index = int(head.group(1))
                        continue
                    if npu_index is None or not cells[1].isdigit() or ':' not in cells[2]:
                        continue
                    pairs = re.findall(r'(\d+)\s*/\s*(\d+)', cells[3])
                    if pairs:
                        used, total = (int(x) for x in pairs[-1])
                        gpu_info.append((npu_index, total - used))
                        npu_index = None
            except Exception as e:
                LOG.warning(f'Get idle gpus failed: {e}, if you have no gpu-driver, ignor it.')
                return []

        sub_gpus = None
        for env_name in ('ASCEND_RT_VISIBLE_DEVICES', 'CUDA_VISIBLE_DEVICES'):
            str_num = os.getenv(env_name, None)
            if str_num:
                sub_gpus = [int(x) for x in str_num.strip().split(',')]
                break

        gpu_info = [x for x in gpu_info if not sub_gpus or x[0] in sub_gpus]
        gpu_info.sort(key=lambda x: x[1], reverse=True)
        LOG.info('Memory left:\n' + '\n'.join([f'{item[0]} GPU, left: {item[1]} MiB' for item in gpu_info]))
        return [info[0] for info in gpu_info]

class RemoteLauncher(LazyLLMLaunchersBase):
    def __new__(cls, *args, sync=False, ngpus=1, **kwargs):
        return getattr(lazyllm.launchers, lazyllm.config['launcher'])(*args, sync=sync, ngpus=ngpus, **kwargs)
