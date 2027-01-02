#!/usr/bin/env python3
"""Print the Lium port plan for a rented VM.

The provider delivers traffic to a port inside the VM. Lium must listen on that
VM port. The portal, validators and renters use the public port. These two
numbers are often different. Never copy one into the other.

Examples:
  python3 scripts/lium_port_plan.py vast 69568041
  python3 scripts/lium_port_plan.py env /root/vast.env
  python3 scripts/lium_port_plan.py pairs --ip 203.0.113.10 --login 22:40022 \\
      --executor 8080:51943 --ssh 2200:51831 --rent 40000:51802 --rent 40001:51886
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request


def _vast_key() -> str:
    key = os.environ.get("VAST_API_KEY") or os.environ.get("GPU_VAST") or ""
    if not key:
        raise SystemExit("GPU_VAST is not set")
    return key


def vast_forwards(instance_id: int) -> tuple[str, dict[int, int]]:
    req = urllib.request.Request(
        "https://console.vast.ai/api/v1/instances/",
        headers={"Authorization": "Bearer " + _vast_key(), "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    instances = data.get("instances") or []
    inst = next((item for item in instances if int(item.get("id") or 0) == instance_id), None)
    if inst is None:
        raise SystemExit(f"Vast instance {instance_id} not found")
    ip = inst.get("public_ipaddr") or ""
    forwards: dict[int, int] = {}
    for key, binds in (inst.get("ports") or {}).items():
        vm_port = int(str(key).split("/", 1)[0])
        if not binds:
            continue
        forwards[vm_port] = int(binds[0]["HostPort"])
    return ip, forwards


def env_forwards(path: str) -> tuple[str, dict[int, int]]:
    ip = ""
    forwards: dict[int, int] = {}
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if line.startswith("export "):
                line = line[len("export ") :]
            if "=" not in line or line.startswith("#"):
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip("\"'")
            if key == "PUBLIC_IPADDR":
                ip = value
            elif key.startswith("VAST_TCP_PORT_"):
                forwards[int(key.removeprefix("VAST_TCP_PORT_"))] = int(value)
            elif key.startswith("OCTA_PORT_"):
                forwards[int(key.removeprefix("OCTA_PORT_"))] = int(value)
    return ip, forwards


def parse_pair(text: str) -> tuple[int, int]:
    left, right = text.split(":", 1)
    return int(left), int(right)


def choose(forwards: dict[int, int]) -> dict:
    if 22 not in forwards:
        raise SystemExit("no forward for VM port 22: management SSH is unknown")
    renting_vm = sorted(port for port in forwards if 40000 <= port <= 40050)
    if not (8080 in forwards and 2200 in forwards and len(renting_vm) >= 3):
        listed = ", ".join(f"{vm}->{forwards[vm]}" for vm in sorted(forwards))
        raise SystemExit(
            "map has no VM ports 8080 and 2200 plus 3 renting ports in 40000-40050. "
            "Do not guess roles from port order. Assign them explicitly with the pairs command. "
            f"Forwards: {listed}"
        )
    return plan_from_roles(22, forwards[22], 8080, forwards[8080], 2200, forwards[2200], [(port, forwards[port]) for port in renting_vm])


def plan_from_roles(
    login_vm: int,
    login_public: int,
    executor_vm: int,
    executor_public: int,
    ssh_vm: int,
    ssh_public: int,
    renting: list[tuple[int, int]],
) -> dict:
    if len(renting) < 3:
        raise SystemExit("need at least 3 renting port pairs")
    return {
        "login_vm": login_vm,
        "login_public": login_public,
        "executor_vm": executor_vm,
        "executor_public": executor_public,
        "ssh_vm": ssh_vm,
        "ssh_public": ssh_public,
        "renting": renting,
    }


def render(ip: str, plan: dict) -> str:
    mappings = "[" + ",".join(f"[{vm},{public}]" for vm, public in plan["renting"]) + "]"
    republish = plan["executor_vm"] != plan["executor_public"]
    lines = [
        f"public_ip {ip}",
        f"management_ssh {ip}:{plan['login_public']} -> vm:{plan['login_vm']}",
        f"executor listen_vm:{plan['executor_vm']} public:{plan['executor_public']}",
        f"lium_ssh listen_vm:{plan['ssh_vm']} public:{plan['ssh_public']}",
        "renting " + " ".join(f"{vm}->{public}" for vm, public in plan["renting"]),
        "",
        "lium mine flags:",
        f"  --ip {ip} --internal-port 8080 --external-port {plan['executor_public']}"
        f" --ssh-port {plan['ssh_vm']} --ssh-public-port {plan['ssh_public']}"
        f" --renting-port-mappings '{mappings}'",
        "",
        "after install, docker executor must publish:",
        f"  {plan['executor_vm']}->8080 and {plan['ssh_vm']}->22",
    ]
    if republish:
        lines += [
            "",
            "REQUIRED FIX: provider forwards the public executor port to VM port "
            f"{plan['executor_vm']}, but lium mine publishes EXTERNAL_PORT "
            f"{plan['executor_public']} on the VM.",
            "Keep EXTERNAL_PORT as the public port. Republish the executor on the VM port:",
            f"  ports: \"{plan['executor_vm']}:8080\" and \"{plan['ssh_vm']}:22\"",
            "Then recreate the executor. Do not register the VM port.",
        ]
    else:
        lines += [
            "",
            "VM port and public port are the same. Default compose publish is enough",
            "if docker listens on the public executor port.",
        ]
    lines += [
        "",
        "outside check, nonce is 32 hex chars:",
        f"  curl -sS -m 10 -o /dev/null -w '%{{http_code}}\\n' "
        f"'http://{ip}:{plan['executor_public']}/miner-identity?nonce=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'",
        "  expected 200 before calling the node installed",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    vast = sub.add_parser("vast")
    vast.add_argument("instance_id", type=int)
    env = sub.add_parser("env")
    env.add_argument("path")
    pairs = sub.add_parser("pairs")
    pairs.add_argument("--ip", required=True)
    pairs.add_argument("--login", required=True, help="VM:PUBLIC for management SSH, usually 22:PUBLIC")
    pairs.add_argument("--executor", required=True, help="VM:PUBLIC for the Lium executor")
    pairs.add_argument("--ssh", required=True, help="VM:PUBLIC for Lium SSH, not management SSH")
    pairs.add_argument("--rent", action="append", required=True, help="VM:PUBLIC renting pair, repeat")
    args = parser.parse_args()

    if args.cmd == "pairs":
        login_vm, login_public = parse_pair(args.login)
        executor_vm, executor_public = parse_pair(args.executor)
        ssh_vm, ssh_public = parse_pair(args.ssh)
        renting = [parse_pair(item) for item in args.rent]
        sys.stdout.write(render(args.ip, plan_from_roles(
            login_vm, login_public, executor_vm, executor_public, ssh_vm, ssh_public, renting
        )))
        return

    if args.cmd == "vast":
        ip, forwards = vast_forwards(args.instance_id)
    else:
        ip, forwards = env_forwards(args.path)
    if not ip:
        raise SystemExit("public IP is missing")
    sys.stdout.write(render(ip, choose(forwards)))


if __name__ == "__main__":
    main()
