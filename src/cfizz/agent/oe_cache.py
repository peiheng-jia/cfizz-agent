"""Whole-chromosome O/E cache shared by isolated Agent render workers."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from .companions import valid_oe_matrix
from . import upstream


def _identity(source, chrom, resolution, balance, normalization):
    stat = source.stat()
    return dict(path=str(source), size=stat.st_size, mtime=stat.st_mtime_ns,
                chrom=chrom, resolution=resolution, balance=balance,
                normalization=normalization, algorithm="cooltools-oe-v1", cfizz_commit=upstream.COMMIT)


def _digest(path):
    checksum = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def _matrix_details(path):
    path = Path(path)
    meta = json.loads(path.with_name(path.stem + "_meta.json").read_text())
    fields = ("chrom", "resolution", "balance", "shape", "start_pos", "end_pos")
    return dict(oe_path=str(path.resolve()), oe_meta={field: meta[field] for field in fields})


def cached_matrix(root, source, chrom, resolution, balance, normalization, events):
    import fcntl

    started = monotonic()
    source = Path(source).resolve()
    identity = _identity(source, chrom, resolution, balance, normalization)
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    directory = Path(root) / key
    directory.mkdir(parents=True, exist_ok=True)
    matrix = directory / "matrix.oe.npy"
    metadata = directory / "matrix.oe_meta.json"
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        hit = valid_oe_matrix(matrix, source, chrom, resolution, balance)
        if hit:
            stored = json.loads(metadata.read_text())
            hit = stored.get("cache_key") == key and stored.get("sha256") == _digest(matrix)
        if not hit:
            # A cancelled worker must never expose partially written arrays.
            with TemporaryDirectory(dir=directory) as temp:
                generated = upstream.compute_oe(
                    mcool_path=str(source), chrom=chrom, resolution=resolution,
                    output_dir=temp, sample_name="matrix", balance=balance, force_recompute=True,
                )
                if not valid_oe_matrix(generated, source, chrom, resolution, balance):
                    raise ValueError("Invalid computed O/E matrix or metadata.")
                if identity != _identity(source, chrom, resolution, balance, normalization):
                    raise ValueError("Hi-C input changed during O/E computation. Retry the render.")
                sidecar = generated.with_name(generated.stem + "_meta.json")
                info = json.loads(sidecar.read_text())
                info.update(cache_key=key, sha256=_digest(generated))
                sidecar.write_text(json.dumps(info))
                os.replace(sidecar, metadata)
                os.replace(generated, matrix)
    events.append(dict(key=key, status="hit" if hit else "miss", chrom=chrom,
                       resolution=resolution, seconds=round(monotonic() - started, 4), **_matrix_details(matrix)))
    return str(matrix)


def prepare_compartment(request, root, normalization, events):
    args = request.kwargs

    def resolve(source):
        return cached_matrix(root, source, args["chrom"], args["resolution"],
                             args["balance"], normalization, events)

    if request.entrypoint == "cfizz.api.plot_hic_compartment":
        if not args.get("oe_companion_path"):
            args["oe_companion_path"] = resolve(args["source_path"])
        else:
            events.append(dict(status="provided", chrom=args["chrom"], resolution=args["resolution"],
                               **_matrix_details(args["oe_companion_path"])))
    elif request.entrypoint == "cfizz.api.generate_multi_compartment_from_mcool":
        args["oe_npy_paths"] = [resolve(source) for source in args.pop("mcool_paths")]
        args.pop("balance")
        request.entrypoint = "cfizz.api.generate_multi_compartment"
