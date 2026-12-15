"""Install and verify a separate, pinned CFIZZ source tree for isolated workers."""
import argparse
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory

COMMIT = "8b2ca00b7fe630bdca2fc81091827a4ec4b5c619"
SOURCE_DIGEST = "0c68c38643ef130dbd5b995a5042e28fd5d23334532ee811a84008f183b0c89a"
REPOSITORY = "https://github.com/Cuixiaojian21/cfizz.git"


def source_path(root):
    return root / "src" if (root / "src" / "cfizz").is_dir() else root


def digest(root):
    package = source_path(root) / "cfizz"
    result = sha256()
    for path in sorted(package.rglob("*.py"), key=lambda p: p.relative_to(package).as_posix()):
        # A wheel install places the separate cfizz.agent distribution beside
        # cfizz.io, cfizz.viz etc. Only hash files owned by the upstream package.
        if path.relative_to(package).parts[0] == "agent":
            continue
        result.update(path.relative_to(package).as_posix().encode() + b"\0")
        result.update(sha256(path.read_bytes().replace(b"\r\n", b"\n")).digest())
    return result.hexdigest()


def verify(root):
    if digest(root) != SOURCE_DIGEST:
        raise ValueError(f"CFIZZ source check failed. Expected unmodified Python files from {COMMIT}.")
    return root


def default_root():
    return Path(sys.prefix) / "share" / "cfizz-agent" / COMMIT


def configured_root():
    configured = os.getenv("CFIZZ_CANONICAL_ROOT")
    root = Path(configured).expanduser().resolve() if configured else default_root()
    if configured or root.exists():
        return verify(root)
    installed = Path(sysconfig.get_path("purelib"))
    if (installed / "cfizz" / "__init__.py").is_file():
        return verify(installed)
    return None


def install():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-checkout", type=Path, help="Use an existing checkout for offline installation.")
    args = parser.parse_args()
    target = default_root()
    if target.exists():
        verify(target)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent) as tmp:
            source = args.from_checkout
            if not source:
                source = Path(tmp) / "checkout"
                subprocess.run(["git", "init", "-q", str(source)], check=True)
                for command in (["remote", "add", "origin", REPOSITORY],
                                ["sparse-checkout", "set", "src/cfizz"],
                                ["fetch", "--depth=1", "--filter=blob:none", "origin", COMMIT],
                                ["checkout", "--detach", "FETCH_HEAD"]):
                    subprocess.run(["git", *command], cwd=source, check=True)
            stage = Path(tmp) / "stage"
            for path in (source / "src" / "cfizz").rglob("*.py"):
                dest = stage / path.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
            verify(stage).rename(target)
    print(f"CFIZZ {COMMIT} installed in {target}")


LOOP_TYPES = {"loop_heatmap", "loop_multi", "loop_diff_region"}
COMPARTMENT_TYPES = {"compartment", "compartment_multi", "compartment_diff_region"}

INTEGRATED_TYPES = {"loop_integrated", "loop_integrated_multi", "tad_multi", "tad_diff_region",
                    "hic_triangle", "hic_triangle_multi", "tracks_integrated"}


SUPPORTED_TYPES = {"hic_square", "hic_multi", "tracks_mixed", "tad_insulation"} | LOOP_TYPES | INTEGRATED_TYPES | COMPARTMENT_TYPES


def select_backend(figure_type, spec, *, args=None):
    """All supported renders use the same verified dependency, including custom styles."""
    if figure_type not in SUPPORTED_TYPES:
        raise ValueError(f"Unsupported CFIZZ figure type: {figure_type}")
    root = configured_root()
    if root is None:
        raise RuntimeError(f"未安装固定版本 CFIZZ {COMMIT[:7]}，请运行 cfizz-install-renderer。")
    return root


def callable_name(figure_type):
    if figure_type == "tad_insulation":
        return "cfizz_bridge.insulation_panel.plot_hic_with_insulation"
    if figure_type == "tracks_mixed":
        return "cfizz.api.integrated.tracks.simple.quick_plot"
    if figure_type in COMPARTMENT_TYPES:
        return "cfizz.viz.compartment.plot_multi_compartment"
    if figure_type in INTEGRATED_TYPES:
        return "cfizz.api.integrated.quick_plot.quick_plot_integrated"
    return "cfizz.viz.heatmap.plot_multi_heatmap"


def render(root, figure_type, **kwargs):
    track_report = figure_type in INTEGRATED_TYPES or figure_type == "tracks_mixed"
    if figure_type in INTEGRATED_TYPES:
        region = kwargs["region"]
        kwargs["region"] = [region.chrom, region.start, region.end]
    return _run(root, {"figure_type": figure_type, "args": kwargs}, report=track_report)


@lru_cache(maxsize=1)
def runtime_signatures():
    """Read every signature in a single isolated import, once per service."""
    try:
        root = configured_root()
        if root:
            names = sorted({callable_name(kind) for kind in SUPPORTED_TYPES})
            return _run(root, {"operation": "signatures", "args": names}, report=True)
    except (RuntimeError, ValueError, OSError):
        # Keep the catalogue available for planning. Rendering requires verification.
        pass
    return {}


def compute_oe(**kwargs):
    """Use the verified library even when the web server runs from source."""
    root = select_backend("compartment", {})
    return Path(_run(root, {"operation": "compute_oe", "args": kwargs}, report=True))


def _run(root, request, *, report):
    payload = json.dumps(request, ensure_ascii=False)
    worker = Path(__file__).with_name("_upstream_worker.py")
    result = subprocess.run([sys.executable, "-I", "-B", str(worker), str(source_path(root))],
                            input=payload, text=True, encoding="utf-8", stderr=subprocess.PIPE,
                            stdout=subprocess.PIPE if report else None)
    if result.returncode:
        raise RuntimeError(f"CFIZZ {COMMIT[:7]}: {result.stderr[-1200:] or result.returncode}")
    if report:
        return json.loads(result.stdout.splitlines()[-1])


if __name__ == "__main__":
    install()
