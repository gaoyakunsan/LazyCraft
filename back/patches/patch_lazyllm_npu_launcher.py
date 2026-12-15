#!/usr/bin/env python3
"""构建期补丁:让 lazyllm launcher 支持 Ascend NPU 空闲卡选择,并在重启时等待显存释放。

背景三个问题(2026-12-15 Qwen3-14B 部署重试风暴排查结论):

1. launcher/base.py 只支持 CUDA_VISIBLE_DEVICES 选空闲卡(nvidia-smi),
   NPU 环境下完全不选卡 => vllm-ascend 默认抓 0/1 卡,已有的健康实例
   占住 0/1 后,所有重试全部 NPU OOM,而 2~5 卡整天空闲。

2. restart() 是 stop() -> sleep(2) -> 重启。vLLM 进程树被 SIGKILL 后
   HBM 显存释放有秒级延迟,2 秒不够,新实例起来时旧显存还没放完,
   连锁 OOM 并留下濒死 EngineCore 孤儿进程。

3. _get_idle_gpus 只认 nvidia-smi 输出,没有 npu-smi 解析。

修复:
- _get_idle_gpus: nvidia-smi 失败时回退 npu-smi info 解析 HBM 空闲;
  环境变量限制同时支持 CUDA_VISIBLE_DEVICES / ASCEND_RT_VISIBLE_DEVICES。
- _wrap_cmd: NPU 环境导出 ASCEND_RT_VISIBLE_DEVICES 选空闲卡;
  CUDA 行为保持不变(仍受 cuda_visible 配置控制)。
- restart: stop 后轮询等待进程树退出(最多 30s)再额外等 3s 让驱动
  回收 HBM,替代固定 sleep(2)。
"""
import sys

CANDIDATES = [
    "/opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm/launcher/base.py",
    "/usr/local/lib/python3.10/site-packages/lazyllm/launcher/base.py",
]

# ---------------------------------------------------------------- 1. restart 等待显存释放
RESTART_OLD = """    def restart(self, *, fixed=False):
        self.stop()
        time.sleep(2)
        self._start(fixed=fixed)
"""

RESTART_NEW = """    def _wait_processes_exit(self, timeout=30):
        # SIGKILL 后 NPU HBM 显存由驱动异步回收,固定 sleep(2) 不够,
        # 会导致下一次启动 NPU OOM。轮询等进程树退出后再额外等 3s。
        if not self.ps:
            return
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                proc = psutil.Process(self.ps.pid)
                alive = bool(proc.children(recursive=True)) or proc.is_running()
            except psutil.NoSuchProcess:
                alive = False
            if not alive:
                time.sleep(3)
                return
            time.sleep(1)
        LOG.warning('stop() processes still alive after %ss, continue anyway.' % timeout)

    def restart(self, *, fixed=False):
        self.stop()
        self._wait_processes_exit()
        self._start(fixed=fixed)
"""

# ---------------------------------------------------------------- 2. 空闲卡探测支持 npu-smi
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

# ---------------------------------------------------------------- 3. NPU 导出 ASCEND_RT_VISIBLE_DEVICES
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
