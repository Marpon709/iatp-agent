"""Launch IATP GIS and bridge with local data and isolated writable directories."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent
WORK = ROOT / ".iatp-runtime"


def start_engine():
    stage = WORK / "engine"
    data = Path(os.environ["IATP_GIS_DATA"])
    os.chdir(stage)
    sys.path.insert(0, str(stage))
    import transport_modes

    transport_modes.webgis_base_dir = lambda: str(data)
    import app

    app.CITY_POI_DIRS["南京"] = str(data / "POI" / "Nanjing")
    app.app.run(host="127.0.0.1", port=int(os.environ["IATP_BACKEND_PORT"]), use_reloader=False)


def wait_ready(process, url, label):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"{label}未就绪（子进程退出码 {process.poll()}）。")


def launch():
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    source = Path(os.environ["IATP_SOURCE_ROOT"])
    desktop = Path(os.environ["IATP_DESKTOP_ROOT"])
    data = desktop / "resources" / "backend"
    python = desktop / "resources" / "runtime" / "python"
    bridge_source = source / "resources" / "bridge"
    stage = WORK / "engine"
    stage.mkdir(parents=True, exist_ok=True)
    files = list((source / "resources" / "backend").glob("*.py"))
    if not files or not (bridge_source / "service.py").is_file() or not (python / "python.exe").is_file() or not (data / "Network" / "Nanjing").is_dir():
        raise ValueError("请检查 IATP 源码、桌面运行包和南京计算数据路径。")
    for file in files:
        shutil.copyfile(file, stage / file.name)
    bridge_stage = WORK / "bridge-source"
    bridge_stage.mkdir(exist_ok=True)
    for file in [*bridge_source.glob("*.py"), bridge_source / "alembic.ini"]:
        shutil.copyfile(file, bridge_stage / file.name)
    shutil.copytree(bridge_source / "migrations", bridge_stage / "migrations", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(bridge_source / "samples", bridge_stage / "samples", dirs_exist_ok=True)
    ini = bridge_stage / "alembic.ini"
    # Alembic 1.14 explicitly reads the Windows locale. The original INI
    # has UTF-8 comments and ASCII settings, so omit comments in the local copy.
    ini.write_text("\n".join(line for line in ini.read_text(encoding="utf-8-sig").splitlines()
                             if not line.lstrip().startswith(("#", ";"))) + "\n", encoding="ascii")

    key_file = os.getenv("IATP_MAP_KEYS_FILE")
    saved = dotenv_values(key_file, interpolate=False) if key_file else {}
    env = {key: value for key, value in os.environ.items() if not key.startswith("DEEPSEEK_")}
    for key in ("TIANDITU_API_KEY", "AMAP_API_KEY"):
        env[key] = env.get(key) or saved.get(key) or saved.get("VITE_" + key) or ""
    env.update(
        IATP_GIS_DATA=str(data), IATP_INSTALL_DIR=str(WORK),
        IATP_BACKEND_PORT=os.getenv("IATP_BACKEND_PORT", "18890"),
        MPLCONFIGDIR=str(WORK / "mpl"), NUMBA_CACHE_DIR=str(WORK / "numba"),
        PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
    )
    upstream = f"http://127.0.0.1:{env['IATP_BACKEND_PORT']}"
    port = os.getenv("IATP_BRIDGE_PORT", "8890")
    engine_env = {**env, "PATH": os.pathsep.join(
        [str(python), str(python / "Library" / "bin"), str(python / "DLLs"), env["PATH"]]
    ), "GDAL_DATA": str(python / "Library" / "share" / "gdal"),
        "PROJ_DATA": str(python / "Library" / "share" / "proj")}
    engine_env["PROJ_LIB"] = engine_env["PROJ_DATA"]
    for variable in ("PYTHONHOME", "PYTHONPATH"):
        engine_env.pop(variable, None)
    bridge_env = {**env, "IATP_SHOWCASE_BACKEND_ROOT": str(data),
                  "IATP_SHOWCASE_WORK_ROOT": str(WORK / "bridge"),
                  "IATP_SHOWCASE_UPSTREAM": upstream}
    # The original logger can include provider query parameters. Keep engine stdout
    # out of persistent logs when map credentials are present.
    processes = []
    try:
        with (WORK / "bridge.log").open("a", encoding="utf-8") as log:
            processes.append(subprocess.Popen(
                [str(python / "python.exe"), "-B", __file__, "--engine"],
                env=engine_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ))
            wait_ready(processes[-1], upstream + "/api/health", "Flask GIS")
            processes.append(subprocess.Popen(
                [sys.executable, "-B", str(bridge_stage / "service.py"), "--skip-backend-start", "--port", port],
                env=bridge_env, stdout=log, stderr=log,
            ))
            wait_ready(processes[-1], f"http://127.0.0.1:{port}/api/showcase/health", "IATP 桥接")
            print(f"IATP GIS 就绪，桥接地址 http://127.0.0.1:{port}", flush=True)
            while all(process.poll() is None for process in processes):
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
            process.wait()


if __name__ == "__main__":
    if "--engine" in sys.argv:
        start_engine()
    else:
        try:
            launch()
        except (KeyError, RuntimeError, ValueError, OSError) as error:
            sys.exit(f"GIS 启动失败（{error}）。桥接日志在 .iatp-runtime/bridge.log。")
