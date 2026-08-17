"""可插拔大气校正执行器注册表（阶段零 P0_A3）。

当前 6S / FLAASH / ACOLITE 三个执行器均为占位（enabled=False），
run_correction 对未接入执行器返回 not_configured，绝不抛错——由 precheck.py
据此进入「询问用户是否降级」流程。

未来接入真实校正器：装好二进制后写一个 run(meta, params) 包装（子进程/Web API），
再 register_executor("6S", real_run, enabled=True)，主链路与视图代码零改动。
"""
import logging

logger = logging.getLogger(__name__)

_REGISTRY = {}


def register_executor(name, run, *, enabled=False, label=""):
    """注册执行器。run(meta, params) -> dict；enabled 控制是否真正执行。"""
    _REGISTRY[str(name).upper()] = {
        "run": run,
        "enabled": bool(enabled),
        "label": label or str(name),
    }


def _noop_runner(label):
    """占位执行器：正常路径不会调用（enabled=False），仅兜底防御。"""
    def _run(meta, params):
        raise NotImplementedError(f"{label} 执行器未接入")
    return _run


# 模块加载即注册三个占位执行器
register_executor("6S", _noop_runner("6S"), enabled=False, label="6S")
register_executor("FLAASH", _noop_runner("FLAASH"), enabled=False, label="FLAASH")
register_executor("ACOLITE", _noop_runner("ACOLITE"), enabled=False, label="ACOLITE")


def run_correction(corrector, meta, params) -> dict:
    """执行（或说明未接入）大气校正。任何情况不抛异常。

    返回 {corrector, executed, status, message, params, output}。
    status: not_configured（占位）/ ok（成功）/ error（执行器异常）。
    """
    key = str(corrector).upper()
    entry = _REGISTRY.get(key)
    if entry is None or not entry["enabled"]:
        label = entry["label"] if entry else str(corrector)
        return {
            "corrector": str(corrector),
            "executed": False,
            "status": "not_configured",
            "message": f"大气校正执行器（{label}）未接入，返回决策参数，不执行校正（待接入执行器）",
            "params": params,
            "output": None,
        }
    try:
        output = entry["run"](meta, params)
        return {
            "corrector": str(corrector),
            "executed": True,
            "status": "ok",
            "message": "大气校正执行完成",
            "params": params,
            "output": output,
        }
    except Exception as exc:  # noqa: BLE001 —— 执行器故障不外抛，转询问用户
        logger.exception("大气校正执行器 %s 运行失败", corrector)
        return {
            "corrector": str(corrector),
            "executed": False,
            "status": "error",
            "message": f"大气校正执行失败：{exc}",
            "params": params,
            "output": None,
        }
