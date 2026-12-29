"""Offline checks. The Lua tests run the real mod against a fake engine (needs: pip install lupa)."""
import json, random, shutil, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import survivorbench as sb

try:
    from lupa import lua54
except ImportError:
    lua54 = None

FAKE = r"""
clock, loops, keys, handle, paused, valid = 0, {}, {}, 0, false, true
os.clock = function() return clock end
print = function(s) LOG = (LOG or "") .. s end
EngineTickAvailable = true
Key = { F7 = 7, F8 = 8, F9 = 9 }
function RegisterKeyBind(k, f) keys[k] = f end
function ExecuteInGameThread(f) f() end
local function add(period, f) handle = handle + 1 loops[handle] = { p = period, n = 0, f = f } return handle end
function LoopInGameThreadAfterFrames(n, f) return add(n, f) end
function LoopInGameThreadWithDelay(ms, f) return add(math.floor(ms / 10), f) end
function CancelDelayedAction(h) loops[h] = nil end
function StaticFindObject(n) return n end
local function actor()
    local a = { loc = {X=0,Y=0,Z=0}, rot = {Pitch=0,Yaw=0,Roll=0}, hidden = false, collide = true }
    function a:IsValid() return valid and not self.gone end
    function a:K2_GetActorLocation() return self.loc end
    function a:K2_GetActorRotation() return self.rot end
    function a:K2_SetActorLocationAndRotation(l, r) self.loc, self.rot = l, r end
    function a:SetActorHiddenInGame(v) self.hidden = v end
    function a:SetActorEnableCollision(v) self.collide = v end
    function a:K2_DestroyActor() self.gone = true end
    return a
end
pawn = actor() pawn.bCanBeDamaged = true
pawn.CharacterMovement = { mode = 1 }
function pawn.CharacterMovement:DisableMovement() self.mode = 0 end
function pawn.CharacterMovement:SetMovementMode(m) self.mode = m end
pc = { Pawn = pawn, input = true }
function pc:IsValid() return valid end
function pc:SetIgnoreMoveInput(v) self.input = not v end
function pc:SetIgnoreLookInput() end
function pc:SetViewTargetWithBlend(t) self.view = t end
pc.PlayerCameraManager = {}
function pc.PlayerCameraManager:GetCameraLocation() return {X=pawn.loc.X-300,Y=0,Z=100} end
function pc.PlayerCameraManager:GetCameraRotation() return {Pitch=0,Yaw=pawn.rot.Yaw,Roll=0} end
function pc.PlayerCameraManager:GetFOVAngle() return 70 end
function pc:GetWorld() return { SpawnActor = function() cam = actor() cam.CameraComponent = { SetFieldOfView = function(s, v) s.fov = v end } return cam end } end
package.preload.UEHelpers = function() return {
    GetPlayerController = function() return pc end,
    GetEngine = function() return { GameUserSettings = nil } end,
    GetGameplayStatics = function() return { IsGamePaused = function() return paused end } end } end
function frame()
    clock = clock + 0.01
    local hs = {} for h in pairs(loops) do hs[#hs + 1] = h end table.sort(hs)
    for _, h in ipairs(hs) do local l = loops[h]
        if l then l.n = l.n + 1 if l.n % l.p == 0 then l.f() end end end
end
"""


@unittest.skipUnless(lua54, "lupa not installed")
class Mod(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copytree(ROOT / "mod/SurvivorBench", self.dir / "m")
        for s in ("routes", "ipc"):
            (self.dir / "m" / s).mkdir()
        self.mod = self.dir / "m"
        self.lua = lua54.LuaRuntime()
        g = self.lua.globals()
        self.lua.execute(FAKE)
        g.package.path = f"{self.mod}/Scripts/?.lua"
        main = self.mod / "Scripts/main.lua"
        self.lua.execute("local f=assert(loadfile(...)) f()", str(main))
        self.g = g

    def frames(self, n, move=False):
        for _ in range(n):
            if move:
                self.lua.execute("pawn.loc={X=pawn.loc.X+10,Y=0,Z=0}")
            self.g.frame()

    def record(self):
        self.g["keys"][7]()
        self.frames(200, True)
        self.g["keys"][9]()
        self.frames(200, True)
        self.g["keys"][7]()
        return (self.mod / "routes/latest.txt").read_text()

    def request(self, route, rid="abc"):
        (self.mod / "ipc/request.txt").write_text(f"{rid}\t{route}\t1\n")

    def events(self):
        p = self.mod / "ipc/events.log"
        return [l.split("\t") for l in p.read_text().splitlines()] if p.exists() else []

    def assert_restored(self):
        self.lua.execute("""assert(pawn.loc.X==home and not pawn.hidden and pawn.collide and pawn.bCanBeDamaged
            and pawn.CharacterMovement.mode==1 and pc.input and pc.view==pawn and cam.gone, 'not restored')""")

    def test_record_then_replay(self):
        name = self.record()
        duration, sections = sb.read_route(self.mod / f"routes/{name}.csv")
        self.assertAlmostEqual(duration, 4, delta=0.1)
        self.assertEqual([s[1] for s in sections], ["Section 1", "Section 2"])
        self.assertAlmostEqual(sections[1][0], 2, delta=0.02)
        self.lua.execute("home=pawn.loc.X")
        self.request(name)
        self.frames(50 + 100 + 200)
        self.assertAlmostEqual(self.lua.eval("pawn.loc.X"), 2000, delta=30)  # halfway along
        self.assertAlmostEqual(self.lua.eval("cam.loc.X"), 1700, delta=30)
        self.frames(250)
        ev = self.events()
        self.assertEqual([e[1] for e in ev], ["accepted", "begin", "end"], self.g.LOG)
        end = dict(p.split("=") for p in ev[-1][2].split(";"))
        self.assertAlmostEqual(int(end["ticks"]), 400, delta=10)
        self.assertEqual(end["paused"], "0")
        self.assert_restored()

    def test_cancel_and_pause_and_bad_route(self):
        name = self.record()
        self.lua.execute("home=pawn.loc.X")
        self.request(name)
        self.frames(200)
        (self.mod / "ipc/cancel.txt").write_text("x")
        self.frames(60)
        self.assertEqual(self.events()[-1][1:], ["error", "msg=cancelled"])
        self.assert_restored()
        self.request("nope", "id2")
        self.frames(60)
        self.assertEqual(self.events()[-1], ["id2", "error", "msg=route file not found"])
        self.g.paused = True
        self.request(name, "id3")
        self.frames(600)
        self.assertNotIn("paused=0", self.events()[-1][2])

    def test_level_change_aborts(self):
        name = self.record()
        self.request(name)
        self.frames(200)
        self.g.valid = False
        self.frames(5)
        self.assertEqual(self.events()[-1][1], "error")
        self.assertIn("level changed", self.events()[-1][2])

    def test_angles_take_the_short_way(self):
        r = self.lua.execute("""local R=require('route') local function p(t,y) return {t,0,0,0,0,y,0,0,0,0,0,y,0,70} end
            return R.at({p(0,170),p(1,-170)},0.5)[6]""")
        self.assertAlmostEqual(r, 180)


def fake_run(seed, slow_town=False, first=False):
    rnd = random.Random(seed)
    t, frames = 0, []
    while t < 120:
        town = t < 40
        ms = rnd.gauss(16 if town else 11, 0.6) * (1.3 if slow_town and town else 1)
        if any(abs(t - x) < 0.008 for x in (52, 71, 95)):
            ms = 70
        elif first and rnd.random() < 0.003:
            ms = 120
        frames.append((t, ms, ms * (0.6 if town else 0.96)))
        t += ms / 1000
    return frames


def fake_doc(label, slow=False, settings="RT=true;sg.ShadowQuality=3"):
    secs = [(0, "Town"), (40, "Wilds"), (90, "Return <fast>")]
    runs = [{"valid": True, "problems": [], "settings": settings,
             "stats": sb.analyse(f := fake_run(i, slow), len(f), 120, secs)} for i in range(3)]
    f = fake_run(9, slow, True)
    return {"label": label, "route": "r", "route_sha": "x", "duration": 120, "settle": 8, "game_build": "1",
            "system": {"gpu": "Fake GPU"}, "runs": runs, "summary": sb.summarise(runs),
            "first_pass": {"problems": [], "stats": sb.analyse(f, len(f), 120, secs)}}


class Report(unittest.TestCase):
    def test_statistics(self):
        s = sb.analyse([(i / 100, 10.0, 9.9) for i in range(990)] + [(9.9 + i / 10, 100.0, 9.0) for i in range(10)], 1000, 10.9)
        self.assertAlmostEqual(s["avg_fps"], 1000 / 10.9)
        self.assertAlmostEqual(s["low1_fps"], 10)
        self.assertAlmostEqual(s["gpu_idle_pct"], 1)

    def test_sections_and_repeats(self):
        s = fake_doc("a")["summary"]
        town, wilds = s["sections"][:2]
        self.assertLess(town["avg_fps"], wilds["avg_fps"])
        self.assertGreater(town["gpu_idle_pct"], 95)
        self.assertLess(wilds["gpu_idle_pct"], 5)
        self.assertEqual([round(h["t"]) for h in s["repeat_hitches"]], [52, 71, 95])
        self.assertFalse(s["frame_generation"])

    def test_presentmon_formats(self):
        for head in ("SwapChainAddress,MsBetweenPresents,CPUStartQPCTimeInMs,MsGPUBusy", "SwapChainAddress,FrameTime,CPUStartQPCTime,GPUBusy"):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "a.csv"
                p.write_text(head + "\n0x1,10,1000,9\n0x1,11,1010,NA\n0x2,5,1000,1\n0x1,1")
                self.assertEqual(sb.read_presentmon(p), [(1000, 10, 9), (1010, 11, None)])

    def test_events(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "e.log"
            p.write_bytes(b"old\tend\tx\r\n")
            ev = sb.Events(p)
            with open(p, "ab") as f:
                f.write(b"id\tbegin\tdur")
            self.assertEqual(ev.poll(), [])
            with open(p, "ab") as f:
                f.write(b"ation=2\r\nid\terror\tmsg=bad thing\r\n")
            it = iter([ev])
            data, now = sb.wait_event(ev, "id", ["begin"], 1, lambda: 5)
            self.assertEqual((data, now), ({"duration": "2"}, 5))

    def test_report(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.html"
            sb.write_report([fake_doc("RT off"), fake_doc("RT on", True, "RT=false;sg.ShadowQuality=3")], out)
            text = out.read_text("utf-8")
            self.assertNotIn("@@", text)
            self.assertNotIn("<fast>", text)
            self.assertIn("RT off vs RT on", text)


if __name__ == "__main__":
    unittest.main()
