"""为桌面端暂存指定平台的 Python 运行时和 seed 依赖。

运行示例：

    uv run python scripts/stage_runtime.py
    uv run python scripts/stage_runtime.py --platform windows-amd64 --bundle

``runtime/<platform>/`` 不进入版本控制。默认写入 ``seed-dev.pth``，让运行时直接使用
仓库里的 seed 源码；``--bundle`` 改为把 seed wheel 安装进运行时的 ``site-packages``，
供打包使用。
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import cast
from urllib.parse import quote

# Windows 控制台默认使用 cp1252，中文进度和错误输出会触发 UnicodeEncodeError。
# CLI 场景下这两个流实际是 TextIOWrapper，但类型声明 TextIO 没有 reconfigure。
for stream in (sys.stdout, sys.stderr):
    cast(TextIOWrapper, stream).reconfigure(encoding="utf-8")

RELEASE = "20261124"
PYTHON_VERSION = "3.14.10"
PYTHON_MINOR = ".".join(PYTHON_VERSION.split(".")[:2])
RELEASE_URL = (
    f"https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE}"
)
REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = REPO_ROOT / "runtime"
SEED_TOP_LEVEL = ("coding_agent", "ai", "agent", "ui")


@dataclass(frozen=True)
class Target:
    """一个 Go 平台名对应的 python-build-standalone 目标。"""

    triple: str
    sha256: str
    windows: bool = False


TARGETS = {
    "darwin-arm64": Target(
        "aarch64-apple-darwin",
        "81fca81fcc8a715288fd12286b66bbdaaf4a0db6818bc91826ddbcffae2ac2cf",
    ),
    "darwin-amd64": Target(
        "x86_64-apple-darwin",
        "8198777467d9d3900417dc1cfd9d512956deaebabe293d08aea5cfa5c70d6957",
    ),
    "linux-amd64": Target(
        "x86_64-unknown-linux-gnu",
        "73ee0629c19e9f87077f318cd50d7e703137c274479ce8e8fd5723e75c86c9bc",
    ),
    "linux-arm64": Target(
        "aarch64-unknown-linux-gnu",
        "2f5df923b202f9054b665c4b4c6ee3fc08bf1ec46cc640bb68ec52aecc658d30",
    ),
    "windows-amd64": Target(
        "x86_64-pc-windows-msvc",
        "72d45d2d16c509293999550c684003b0411ab9ec6e473675d1df2af5be050790",
        windows=True,
    ),
    "windows-arm64": Target(
        "aarch64-pc-windows-msvc",
        "ca7446cb0a7c65782bffecc75f02bc305088fd5ab59c47075d06359372371a68",
        windows=True,
    ),
}


def host_target() -> str:
    """返回当前机器对应的 TARGETS 键。"""
    systems = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}
    machines = {
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86_64": "amd64",
        "amd64": "amd64",
    }
    system = systems.get(platform.system())
    machine = machines.get(platform.machine().lower())
    if system is None or machine is None:
        raise SystemExit(f"不支持的平台：{platform.system()}/{platform.machine()}")
    name = f"{system}-{machine}"
    if name not in TARGETS:
        raise SystemExit(f"没有为 {name} 提供运行时")
    return name


def archive_name(target: Target) -> str:
    """返回 python-build-standalone 归档文件名。"""
    return f"cpython-{PYTHON_VERSION}+{RELEASE}-{target.triple}-install_only_stripped.tar.gz"


def runtime_dir(platform_name: str) -> Path:
    """返回某平台的运行时目录。"""
    return RUNTIME_ROOT / platform_name


def python_executable(root: Path, target: Target) -> Path:
    """返回运行时里的 Python 解释器。"""
    if target.windows:
        return root / "python" / "python.exe"
    return root / "python" / "bin" / "python3"


def site_packages(root: Path, target: Target) -> Path:
    """返回运行时里的 site-packages 目录。"""
    if target.windows:
        return root / "python" / "Lib" / "site-packages"
    return root / "python" / "lib" / f"python{PYTHON_MINOR}" / "site-packages"


def sha256(path: Path) -> str:
    """计算文件的 SHA-256。"""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_archive(target: Target) -> Path:
    """下载并校验归档，已缓存且校验通过时直接复用。"""
    cache = RUNTIME_ROOT / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / archive_name(target)
    if path.is_file() and sha256(path) == target.sha256:
        print(f"复用归档 {path}")
        return path
    url = f"{RELEASE_URL}/{quote(archive_name(target), safe='')}"
    print(f"下载 {url}")
    with urllib.request.urlopen(url) as response, path.open("wb") as file:
        shutil.copyfileobj(response, file)
    actual = sha256(path)
    if actual != target.sha256:
        path.unlink()
        raise SystemExit(f"校验失败：期望 {target.sha256}，实际 {actual}")
    return path


def extract(archive: Path, destination: Path) -> None:
    """把归档解压到运行时目录。

    Linux 归档的 ``share/terminfo`` 含仅大小写不同的同名链接，在大小写不敏感的文件系统上
    会解析成自引用。桌面端的 RPC 进程不依赖这份 terminfo，跳过它。
    """
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        members = [
            member
            for member in tar.getmembers()
            if not member.name.startswith("python/share/terminfo/")
        ]
        tar.extractall(destination, members=members, filter="data")


def run(command: list[str], cwd: Path | None = None) -> None:
    """运行命令并在失败时终止。"""
    print("+ " + " ".join(command))
    subprocess.run(command, cwd=cwd, check=True)


def export_requirements(destination: Path) -> None:
    """从 uv.lock 导出主依赖。"""
    run(
        [
            "uv",
            "export",
            "--quiet",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements.txt",
            "-o",
            str(destination),
        ]
    )


def install_dependencies(requirements: Path, root: Path, target: Target) -> None:
    """把主依赖安装到运行时的 site-packages。"""
    if target.triple == TARGETS[host_target()].triple:
        run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(python_executable(root, target)),
                "--only-binary",
                ":all:",
                "-r",
                str(requirements),
            ]
        )
        return
    run(
        [
            "uv",
            "pip",
            "install",
            "--target",
            str(site_packages(root, target)),
            "--python-platform",
            target.triple,
            "--python-version",
            PYTHON_MINOR,
            "--only-binary",
            ":all:",
            "-r",
            str(requirements),
        ]
    )


def remove_installed_seed(root: Path, target: Target) -> None:
    """删除 site-packages 里的 seed 包和元数据。"""
    packages = site_packages(root, target)
    for name in SEED_TOP_LEVEL:
        shutil.rmtree(packages / name, ignore_errors=True)
    for dist_info in packages.glob("seed-*.dist-info"):
        shutil.rmtree(dist_info, ignore_errors=True)


def write_editable_path(root: Path, target: Target) -> None:
    """写入指向仓库根目录的 .pth，让运行时使用仓库源码。"""
    remove_installed_seed(root, target)
    packages = site_packages(root, target)
    packages.mkdir(parents=True, exist_ok=True)
    relative = Path(os.path.relpath(REPO_ROOT, packages)).as_posix()
    (packages / "seed-dev.pth").write_text(f"{relative}\n", encoding="utf-8")
    print(f"开发模式：{packages / 'seed-dev.pth'} -> {relative}")


def install_seed(root: Path, target: Target) -> None:
    """把 seed wheel 安装进运行时的 site-packages。"""
    packages = site_packages(root, target)
    (packages / "seed-dev.pth").unlink(missing_ok=True)
    remove_installed_seed(root, target)
    if target.triple == TARGETS[host_target()].triple:
        run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(python_executable(root, target)),
                "--no-deps",
                str(REPO_ROOT),
            ]
        )
        return
    run(
        [
            "uv",
            "pip",
            "install",
            "--target",
            str(packages),
            "--python-platform",
            target.triple,
            "--python-version",
            PYTHON_MINOR,
            "--no-deps",
            str(REPO_ROOT),
        ]
    )


def linked_libraries(path: Path) -> list[str]:
    """返回 Mach-O 文件加载的动态库路径。"""
    result = subprocess.run(
        ["otool", "-L", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    libraries = []
    for line in result.stdout.splitlines()[1:]:
        dependency = line.strip().split(" (compatibility")[0].strip()
        if dependency:
            libraries.append(dependency)
    return libraries


def prepare_macos_libs(root: Path, target: Target) -> None:
    """修正 macOS 隐藏 dylib 目录，使 MyGo 能把它打进应用资源。

    MyGo 跳过资源里的隐藏目录，而 Pillow 的 macOS wheel 把动态库放在 ``PIL/.dylibs``。
    这里改名为 ``PIL/dylibs``，用 install_name_tool 改写扩展模块的加载路径，再恢复
    ad-hoc 签名；打包时 MyGo 会用正式签名重新签这些 Mach-O 文件。
    """
    if not target.triple.endswith("-apple-darwin"):
        return
    for directory in sorted(site_packages(root, target).rglob(".dylibs")):
        if not directory.is_dir():
            continue
        renamed = directory.with_name(directory.name[1:])
        if renamed.exists():
            raise SystemExit(f"无法重命名 {directory}：{renamed} 已存在")
        directory.rename(renamed)
        candidates = sorted(renamed.parent.rglob("*.so")) + sorted(
            renamed.rglob("*.dylib")
        )
        for candidate in candidates:
            try:
                dependencies = linked_libraries(candidate)
            except FileNotFoundError as error:
                raise SystemExit("需要 macOS 命令行工具提供 otool") from error
            changed = False
            for dependency in dependencies:
                if "@loader_path/.dylibs/" not in dependency:
                    continue
                replacement = dependency.replace(
                    "@loader_path/.dylibs/", "@loader_path/dylibs/"
                )
                run(
                    [
                        "install_name_tool",
                        "-change",
                        dependency,
                        replacement,
                        str(candidate),
                    ]
                )
                changed = True
            if changed:
                run(["codesign", "--force", "--sign", "-", str(candidate)])


def clean_bytecode(root: Path) -> None:
    """删除运行时里的字节码缓存。"""
    for directory in list(root.rglob("__pycache__")):
        shutil.rmtree(directory, ignore_errors=True)
    for pattern in ("*.pyc", "*.pyo"):
        for path in root.rglob(pattern):
            path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform",
        choices=sorted(TARGETS),
        default=None,
        help="目标平台，默认当前机器",
    )
    parser.add_argument(
        "--bundle",
        action="store_true",
        help="把 seed wheel 安装进运行时，而不是写入 seed-dev.pth",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="删除已有运行时并重新解压",
    )
    args = parser.parse_args()

    platform_name = args.platform or host_target()
    target = TARGETS[platform_name]
    root = runtime_dir(platform_name)
    if args.force and root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)

    python = python_executable(root, target)
    if not python.is_file() or args.force:
        archive = download_archive(target)
        extract(archive, root)

    with tempfile.TemporaryDirectory() as directory:
        requirements = Path(directory) / "requirements.txt"
        export_requirements(requirements)
        install_dependencies(requirements, root, target)

    if args.bundle:
        install_seed(root, target)
    else:
        write_editable_path(root, target)

    prepare_macos_libs(root, target)

    if target.triple == TARGETS[host_target()].triple:
        with tempfile.TemporaryDirectory() as smoke_dir:
            run(
                [
                    str(python),
                    "-c",
                    "import coding_agent; print(coding_agent.__file__)",
                ],
                cwd=Path(smoke_dir),
            )
    clean_bytecode(root)
    print(f"完成：{root}")


if __name__ == "__main__":
    main()
