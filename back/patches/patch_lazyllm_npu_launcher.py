#!/usr/bin/env python3
"""构建期补丁:让 lazyllm launcher 支持 Ascend NPU 空闲卡选择,并修复部署生命周期缺陷。

背景(2026-12-15 Qwen3-14B 部署连环故障排查结论,模拟复现已验证):

1. launcher/base.py 只支持 CUDA_VISIBLE_DEVICES 选空闲卡(nvidia-smi),
   NPU 环境下完全不选卡 => vllm-ascend 默认抓 0/1 卡,已有的健康实例
   占住 0/1 后,所有重试全部 NPU OOM,而其余卡整天空闲。
2. ASCEND_RT_VISIBLE_DEVICES 卡号必须升序,按空闲显存排序选出的卡号
   可能是降序(如 [1, 0]),驱动直接拒绝(EE1001)。
3. restart() 是 stop() -> sleep(2) -> 重启。vLLM 进程树被 SIGKILL 后
   HBM 显存释放有秒级延迟,2 秒不够,新实例起来时旧显存还没放完,
   连锁 OOM 并留下濒死 EngineCore 孤儿进程。
4. cancel/stop 后部署线程的 verify/restart 循环不感知取消,会拉起
   无人管理的僵尸实例,与后续部署抢卡互相打崩。
5. restart 每次向 all_processes 追加条目,第二次起 launcher.status 抛
   RuntimeError('More than one tasks...'),InferServer 状态轮询永久 500,
   记录冻结。
6. _wait_processes_exit 用 is_running() 判存活,僵尸进程被误判存活,
   白等 30s。

修复:
- _get_idle_gpus: nvidia-smi 失败时回退 npu-smi info 解析 HBM 空闲;
  环境变量限制同时支持 CUDA_VISIBLE_DEVICES / ASCEND_RT_VISIBLE_DEVICES。
- _wrap_cmd: NPU 环境导出 ASCEND_RT_VISIBLE_DEVICES(卡号升序);
  CUDA 行为保持不变(仍受 cuda_visible 配置控制)。
- stop() 置位 _stopped 取消标记;start() 重试循环检测标记后安静退出;
  restart() 保留原语义(自身重启不视为外部取消)。
- _start 向 all_processes 注册时按 Job 身份替换而非追加。
- _wait_processes_exit 僵尸感知。
"""
import sys

CANDIDATES = [
    "/opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm/launcher/base.py",
    "/usr/local/lib/python3.10/site-packages/lazyllm/launcher/base.py",
    "/tmp/LazyLLM/lazyllm/launcher/base.py",
]

# ---------------------------------------------------------------- 1. restart 等待显存释放 + 取消标记保留
RESTART_OLD = """    def restart(self, *, fixed=False):
        self.stop()
        time.sleep(2)
        self._start(fixed=fixed)
"""

RESTART_NEW = """    def _wait_processes_exit(self, timeout=30):
        # SIGKILL 后 NPU HBM 显存由驱动异步回收,固定 sleep(2) 不够,
        # 会导致下一次启动 NPU OOM。轮询等进程树退出后再额外等 3s。
        # 僵尸/已死进程按"已退出"处理,否则 is_running() 会对僵尸误判存活、白等 30s。
        if not self.ps:
            return
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                proc = psutil.Process(self.ps.pid)
                st = proc.status()
                alive = st not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD) and \\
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
"""

# ---------------------------------------------------------------- 2. start() 重试循环感知外部取消
START_LOOP_OLD = """            if restart > 0:
                for ii in range(restart):
                    LOG.warning(f'Job failed, restarting... ({ii + 1}/{restart})')
                    self.restart(fixed=fixed)
                    if self._fixed_cmd.checkf(self): break
"""

START_LOOP_NEW = """            if restart > 0:
                for ii in range(restart):
                    if getattr(self, '_stopped', False):
                        # 作业已被外部取消(cancel/stop),部署线程不得再重启,
                        # 否则会拉起无人管理的僵尸实例与后续部署抢卡互殴
                        LOG.warning('Job cancelled externally, stop retrying.')
                        return
                    LOG.warning(f'Job failed, restarting... ({ii + 1}/{restart})')
                    self.restart(fixed=fixed)
                    if self._fixed_cmd.checkf(self): break
"""

# ---------------------------------------------------------------- 3. stop() 置位取消标记
STOP_OLD = """        def stop(self):
            if self.ps:
                try:
                    parent = psutil.Process(self.ps.pid)
                    for child in parent.children(recursive=True):
                        child.kill()
                    parent.kill()
"""

STOP_NEW = """        def stop(self):
            self._stopped = True  # 外部取消标记:start() 的重试循环据此停止复活作业
            if self.ps:
                try:
                    parent = psutil.Process(self.ps.pid)
                    for child in parent.children(recursive=True):
                        child.kill()
                    parent.kill()
"""

# ---------------------------------------------------------------- 4. all_processes 按身份替换而非追加
APPEND_OLD = """        else:
            self._launcher.all_processes[self._launcher._id].append((self.jobid, self))
"""

APPEND_NEW = """        else:
            procs = self._launcher.all_processes[self._launcher._id]
            entry = (self.jobid, self)
            for i, e in enumerate(procs):
                if e[1] is self:
                    procs[i] = entry  # 同一 Job 重启:替换而非追加,避免 launcher.status 抛 RuntimeError
                    break
            else:
                procs.append(entry)
"""

# ---------------------------------------------------------------- 5. 空闲卡探测支持 npu-smi
IDLE_OLD = """    def _get_idle_gpus(self):
        try:
            order_list = subprocess.check_output(
                ['nvidia-smi', '--query-gpu=index,memory.free', '--format=csv,noheader,nounits'],
                encoding='utf-8'
            )
        except Exception as e:
            LOG.warning(f'Get idle gpus failed: {e}, if you have no gpu-driver, ignor it.')
            return []
        lines = order_list.strip().split('\\n')

        str_num = os.getenv('CUDA_VISIBLE_DEVICES', None)
        if str_num:
            sub_gpus = [int(x) for x in str_num.strip().split(',')]

        gpu_info = []
        for line in lines:
            index, memory_free = line.split(', ')
            if not str_num or int(index) in sub_gpus:
                gpu_info.append((int(index), int(memory_free)))
        gpu_info.sort(key=lambda x: x[1], reverse=True)
        LOG.info('Memory left:\\n' + '\\n'.join([f'{item[0]} GPU, left: {item[1]} MiB' for item in gpu_info]))
        return [info[0] for info in gpu_info]
"""

IDLE_NEW = """    def _get_idle_gpus(self):
        gpu_info = []
        try:
            order_list = subprocess.check_output(
                ['nvidia-smi', '--query-gpu=index,memory.free', '--format=csv,noheader,nounits'],
                encoding='utf-8'
            )
            for line in order_list.strip().split('\\n'):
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
                    head = re.match(r'(\\d+)\\s+\\S', cells[1] or '')
                    if head:
                        npu_index = int(head.group(1))
                        continue
                    if npu_index is None or not cells[1].isdigit() or ':' not in cells[2]:
                        continue
                    pairs = re.findall(r'(\\d+)\\s*/\\s*(\\d+)', cells[3])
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
        LOG.info('Memory left:\\n' + '\\n'.join([f'{item[0]} GPU, left: {item[1]} MiB' for item in gpu_info]))
        return [info[0] for info in gpu_info]
"""

# ---------------------------------------------------------------- 6. NPU 导出 ASCEND_RT_VISIBLE_DEVICES
WRAP_OLD = """        def _wrap_cmd(self, cmd):
            if self._launcher.ngpus == 0:
                return cmd
            gpus = self._launcher._get_idle_gpus()
            if gpus and lazyllm.config['cuda_visible']:
                if self._launcher.ngpus is None:
                    empty_cmd = f'export CUDA_VISIBLE_DEVICES={gpus[0]} && '
                elif self._launcher.ngpus <= len(gpus):
                    empty_cmd = 'export CUDA_VISIBLE_DEVICES=' + \\
                                ','.join([str(n) for n in gpus[:self._launcher.ngpus]]) + ' && '
                else:
                    error_info = (f'Not enough GPUs available. Requested {self._launcher.ngpus} GPUs, '
                                  f'but only {len(gpus)} are available.')
                    LOG.error(error_info)
                    raise error_info
            else:
                empty_cmd = ''
            return empty_cmd + cmd
"""

WRAP_NEW = """        def _wrap_cmd(self, cmd):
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
                    empty_cmd = 'export ASCEND_RT_VISIBLE_DEVICES=' + \\
                                ','.join([str(n) for n in selected]) + ' && '
                elif lazyllm.config['cuda_visible']:
                    if self._launcher.ngpus is None:
                        empty_cmd = f'export CUDA_VISIBLE_DEVICES={selected[0]} && '
                    else:
                        empty_cmd = 'export CUDA_VISIBLE_DEVICES=' + \\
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
"""

REPLACEMENTS = [
    ("restart/wait", RESTART_OLD, RESTART_NEW),
    ("start-loop", START_LOOP_OLD, START_LOOP_NEW),
    ("stop-flag", STOP_OLD, STOP_NEW),
    ("start-append", APPEND_OLD, APPEND_NEW),
    ("idle-gpus", IDLE_OLD, IDLE_NEW),
    ("wrap-cmd", WRAP_OLD, WRAP_NEW),
]

MARK = "_wait_processes_exit"

for path in CANDIDATES:
    try:
        src = open(path).read()
    except OSError:
        continue
    if MARK in src:
        print(f"SKIP(already patched): {path}")
        continue
    cur = src
    ok = True
    for name, old, new in REPLACEMENTS:
        if old not in cur:
            print(f"WARN(anchor not found: {name}): {path}")
            ok = False
            break
        cur = cur.replace(old, new)
    if ok:
        open(path, "w").write(cur)
        print(f"PATCHED: {path}")
