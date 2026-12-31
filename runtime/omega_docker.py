"""Image build/run facade for the local OCI store and rootless engine."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Sequence

try:
    from .omega_engine import RootlessEngine
    from .omega_oci import OciImageStore, OciError
except ImportError:  # direct script execution
    from omega_engine import RootlessEngine
    from omega_oci import OciImageStore, OciError


class DockerEquivalent:
    """A local image facade; it never pulls from registries or invokes a shell."""

    def __init__(self, root: str | Path = ".omega-engine") -> None:
        self.root = Path(root).resolve()
        self.store = OciImageStore(self.root / "images")
        self.engine = RootlessEngine(self.root)

    def build(
        self,
        tag: str,
        context: str | Path,
        *,
        command: list[str] | None = None,
        environment: dict[str, str] | None = None,
        working_dir: str = "/",
    ):
        layer = self.store.layer_from_directory(context)
        return self.store.create_image(
            tag,
            layers=[layer],
            command=command,
            environment=environment,
            working_dir=working_dir,
        )

    def run(
        self,
        image: str,
        service: str,
        *,
        command: Sequence[str] | None = None,
        environment: dict[str, str] | None = None,
        isolation: str = "process",
    ):
        reference = self.store.get(image)
        config = json.loads(self.store.blob(reference.manifest["config"]["digest"]))
        rootfs = self.root / "rootfs" / service
        if rootfs.exists():
            shutil.rmtree(rootfs)
        rootfs.mkdir(parents=True)
        for layer in reference.manifest.get("layers", []):
            self.store.extract_layer(layer["digest"], rootfs)
        image_config = config.get("config", {})
        argv = list(command or image_config.get("Cmd") or [])
        if not argv:
            raise OciError("image has no command; pass command explicitly")
        env = dict(environment or {})
        for item in image_config.get("Env", []):
            key, separator, value = item.partition("=")
            if separator:
                env.setdefault(key, value)
        working_dir = str(image_config.get("WorkingDir") or "/")
        cwd = rootfs / working_dir.lstrip("/")
        cwd.mkdir(parents=True, exist_ok=True)
        return self.engine.start(
            service,
            argv,
            environment=env,
            working_dir=cwd,
            isolation=isolation,
        )


def _cli() -> int:
    parser = argparse.ArgumentParser(prog="omega-docker")
    parser.add_argument("--root", default=".omega-engine")
    sub = parser.add_subparsers(dest="action", required=True)
    build = sub.add_parser("build")
    build.add_argument("--tag", required=True)
    build.add_argument("--context", default=".")
    build.add_argument("--command", nargs="+", required=True)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("image")
    run = sub.add_parser("run")
    run.add_argument("image")
    run.add_argument("--name", required=True)
    run.add_argument("--command", nargs="+")
    args = parser.parse_args()
    facade = DockerEquivalent(args.root)
    if args.action == "build":
        ref = facade.build(args.tag, args.context, command=args.command)
        print(json.dumps({"name": ref.name, "digest": ref.digest}, indent=2))
    elif args.action == "inspect":
        print(json.dumps(facade.store.get(args.image).manifest, indent=2))
    else:
        facade.run(args.image, args.name, command=args.command)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
