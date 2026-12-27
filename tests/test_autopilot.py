import shutil, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autopilot

NODE = "11111111-2222-3333-4444-555555555555"
CHAT = "42"
OFFER = {"id": 900, "machine_id": 7, "num_gpus": 1, "gpu_name": "RTX 5090", "gpu_ram": 32768, "dph_total": 0.40,
         "direct_port_count": 20, "reliability2": 0.99, "inet_down": 900, "inet_up": 900, "cpu_ram": 65536,
         "disk_space": 500, "storage_cost": 0.2, "geolocation": "ES"}


class Vast:
    def __init__(self):
        self.offer_now = dict(OFFER)
        self.created, self.live, self.create_error = [], {}, None

    def offers(self):
        return [self.offer_now]

    def offer(self, machine_id, num_gpus):
        return self.offer_now

    def add_ssh_key(self, key):
        pass

    def create(self, ask_id, label):
        self.created.append(label)
        self.live[500] = {"label": label, "intended_status": "running", "public_ipaddr": "1.2.3.4",
                          "ports": {"22/tcp": [{"HostPort": "2222"}]}}
        if self.create_error:
            raise self.create_error
        return 500, None

    def instance(self, instance_id):
        return self.live.get(instance_id)

    def find_by_label(self, label):
        return next((i for i, v in self.live.items() if v["label"] == label), None)

    def destroy(self, instance_id):
        self.live.pop(instance_id, None)


class Lium:
    def __init__(self):
        self.deleted, self.rented = [], False

    def market(self):
        rate = {"spot_rate": 0.9, "spot_util": 0.8}
        return {autopilot.scanner.key("RTX 5090"): rate}, {}

    def register_token(self):
        return "token"

    def node(self, node_id):
        return {"rented": self.rented, "computed_status": {"status": "RENTED" if self.rented else "AVAILABLE"}}

    def delete_node(self, node_id):
        self.deleted.append(node_id)


class Telegram:
    def __init__(self):
        self.sent, self.queue, self.down = [], [], False

    def send(self, text, buttons=None):
        self.sent.append((text, buttons))

    def updates(self, offset, wait):
        if self.down:
            raise RuntimeError("down")
        queue, self.queue = self.queue, []
        return queue

    def answer(self, callback_id):
        pass

    def button(self, prefix):
        return next(d for _, b in reversed(self.sent) if b for row in b for _, d in row if d.startswith(prefix))

    def tap(self, data, user=CHAT):
        self.queue.append({"update_id": 1, "callback_query": {
            "id": "c", "data": data, "from": {"id": int(user)}, "message": {"chat": {"id": int(user)}}}})


class Host:
    def __init__(self):
        self.setup, self.install, self.boot, self.load = "OK", "EXIT 0", "old", "99"

    def run(self, machine, command, stdin=None, timeout=60):
        if command.startswith("if grep -q '^SETUP-OK'"):
            return 0, self.setup
        if command.startswith("cat /proc/sys/kernel/random/boot_id; "):
            return 0, "new\n595.112"
        if command.startswith("cat /proc"):
            return 0, self.boot
        if command.startswith("grep -aoE"):
            return 0, f"provider.lium.io/nodes/{NODE}\n{self.install}"
        if "utilization.gpu" in command:
            return 0, self.load
        return 0, ""


class AutopilotTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "key.pub").write_text("ssh-ed25519 test")
        self.cfg = autopilot.Config({"TELEGRAM_CHAT_ID": CHAT, "SSH_KEY": str(self.dir / "key"),
                                     "STATE_DIR": str(self.dir)})
        self.now = 1000.0
        self.vast, self.lium, self.tg, self.host = Vast(), Lium(), Telegram(), Host()
        self.bot = self.make()

    def make(self):
        return autopilot.Autopilot(self.cfg, self.vast, self.lium, self.tg, self.host, clock=lambda: self.now)

    def tick(self, seconds=30, times=1):
        for _ in range(times):
            self.now += seconds
            self.bot.tick(wait=0)

    def machine(self):
        return next(iter(self.bot.state["machines"].values()))

    def rent(self):
        self.tick()
        self.tg.tap(self.tg.button("rent:"))
        self.tick()

    def go_live(self):
        self.rent()
        self.tick(times=4)
        self.assertEqual(self.machine()["state"], "live")

    def test_scan_only_proposes(self):
        self.tick(times=3)
        self.assertEqual(self.vast.created, [])
        self.assertEqual(sum(1 for _, b in self.tg.sent if b), 1)

    def test_unprofitable_is_not_proposed(self):
        self.vast.offer_now["dph_total"] = 1.2
        self.tick()
        self.assertEqual(self.tg.sent, [])

    def test_stranger_cannot_rent(self):
        self.tick()
        self.tg.tap(self.tg.button("rent:"), user="13")
        self.tick()
        self.assertEqual(self.vast.created, [])

    def test_double_tap_rents_once(self):
        self.tick()
        data = self.tg.button("rent:")
        self.tg.tap(data)
        self.tg.tap(data)
        self.tick()
        self.assertEqual(len(self.vast.created), 1)

    def test_stale_or_dearer_offer_is_not_rented(self):
        self.tick()
        self.tg.tap(self.tg.button("rent:"))
        self.tick(seconds=autopilot.PROPOSAL_TTL + 1)
        self.assertEqual(self.vast.created, [])
        self.bot.state["skipped"] = {}
        self.tick(seconds=autopilot.PROPOSAL_TTL)
        self.vast.offer_now["dph_total"] = 0.5
        self.tg.tap(self.tg.button("rent:"))
        self.tick()
        self.assertEqual(self.vast.created, [])

    def test_full_cycle_with_restart_and_expiry(self):
        self.go_live()
        self.bot = self.make()
        self.lium.rented = True
        self.tick(seconds=autopilot.LIVE_CHECK_EVERY)
        self.assertIn("RENTED", self.tg.sent[-1][0])
        self.tick(seconds=24 * 3600)
        self.assertEqual(self.bot.state["machines"], {})
        self.assertEqual(self.vast.live, {})
        self.assertEqual(self.lium.deleted, [NODE])

    def test_extend_once(self):
        self.go_live()
        expires = self.machine()["expires"]
        self.now = expires - 1800
        self.tick()
        data = self.tg.button("extend:")
        self.tg.tap(data)
        self.tg.tap(data)
        self.tick()
        self.assertEqual(self.machine()["expires"], expires + 24 * 3600)

    def test_failed_setup_is_destroyed(self):
        self.host.setup = "FAIL"
        self.rent()
        self.tick(times=2)
        self.assertEqual(self.vast.live, {})
        self.assertEqual(self.bot.state["machines"], {})

    def test_lost_create_response_is_recovered_by_label(self):
        self.vast.create_error = TimeoutError()
        self.rent()
        self.tick()
        self.assertEqual(self.machine()["instance_id"], 500)
        self.assertEqual(len(self.vast.created), 1)

    def test_expiry_works_without_telegram(self):
        self.go_live()
        self.tg.down = True
        self.tick(seconds=25 * 3600)
        self.assertEqual(self.vast.live, {})

    def test_idle_cards_alert_once(self):
        self.go_live()
        self.host.load = "0"
        self.tick(seconds=autopilot.LIVE_CHECK_EVERY, times=6)
        self.assertEqual(sum("не загружены" in t for t, _ in self.tg.sent), 1)


if __name__ == "__main__":
    unittest.main()
