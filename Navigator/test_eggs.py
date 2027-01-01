"""Run without keyboard, mouse, launcher or a live game."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import chests
import eggs
import launch
from test_combat import state


class Eggs(TestCase):
    def setUp(self):
        self.egg = eggs.Egg(100, 17, "EggRare", 0, 100, 1)
        self.f = replace(state(), world=100, x=0, y=100, z=0, locked=0, in_battle=False,
                         motion_ms=1000, width=1920, height=1080, grounded=True,
                         forward=(0,0,1), top_page="pageMainCity", current=101)
        self.sample = eggs.Sample(1000, 17, {17:self.egg}, set())
        self.driver = Mock(spot=self.egg.point)

    def test_dynamic_kinds_two_maps_and_no_chest_history(self):
        rows = ("100,101,1000,17,-1,1,18,17;17,EggRare,0,100,1,1;18,EggPlain,1,100,2,0;"
                "19,ChestSilver,3,4,5,1;20,EggUnknown,3,4,5,1;21,EggSpecial,3,4,5,-1"
                "|101;17,EggElement,1,3,2,1;99,EggSpecial,9,8,7,1")
        s = eggs.decode(rows,self.f)
        self.assertEqual(s.active,{17:self.egg})
        self.assertEqual(s.complete,{18})
        self.assertEqual(s.ready,17)
        self.assertEqual(set(eggs.selected(s.remote,["EggSpecial"])),{99})
        self.assertEqual(s.remote[17].point.name,"元素蛋")
        self.assertEqual(s.remote[17].world,101)
        self.assertEqual(set(chests.decode(rows,self.f).active),{19})
        with self.assertRaises(ValueError):
            eggs.validate([])
        with self.assertRaises(ValueError):
            eggs.validate(["ChestEnemies"])

    def test_dismount_animation_result_and_fresh_prompt(self):
        riding = replace(self.f,mount=6)
        air = replace(self.f,grounded=False,motion_ms=1100)
        panel = replace(self.f,top_page="pageGetPetEgg")
        movie = replace(self.f,top_page="pageExclusive")
        other = replace(self.f,top_page="pageCommonTip")
        driver = self.driver
        events = []
        driver.key.side_effect = lambda k: events.append(chr(k))
        def click(frame, point, verify, **kw):
            self.assertEqual(point,(900,950))
            self.assertTrue(verify(panel))
            self.assertFalse(verify(self.f))
            events.append("close")
            return True
        driver.click.side_effect = click
        driver.wait.side_effect = [air,self.f,self.f,self.f,movie,other,panel,self.f]
        feed = Mock()
        done = replace(self.sample,ms=3000,ready=0,complete={17},active={})
        feed.sample.side_effect = [
            self.sample,replace(self.sample,ms=1100),self.sample,
            replace(self.sample,ms=1160,ready=8),replace(self.sample,ms=1270),
            replace(done,ms=1380),replace(done,hint=("pageCommonTip",12,12)),
            replace(done,hint=("pageGetPetEgg",900,950)),done,
        ]
        mover = chests.Collector(feed,True,Mock()).mover(driver)
        mover.keys = Mock()
        mover.pickup = eggs.EggInput(self.egg,1)
        mover.used_forward = True
        self.assertEqual(eggs.collect(mover,feed,self.egg,1,riding),self.f)
        self.assertEqual(events,["W","T","F","close"])
        driver.transfer.assert_not_called()
        mover.keys.assert_called_with()

    def replay_receipt(self, frames):
        # Replay the special egg at the end of the 17:40 flight. Each tuple
        # describes an observed prompt, never desktop keyboard input.
        egg = replace(self.egg, kind="EggSpecial")
        current = replace(self.sample, active={17:egg})
        feed = Mock()
        mover = chests.Collector(feed, True, Mock()).mover(self.driver)
        mover.pickup = eggs.EggInput(egg,1)
        mover.keys = Mock()
        end_ms = frames[-1][0]+2000
        done = replace(current,ms=end_ms,ready=0,active={},complete={17})
        self.driver.wait.side_effect = [
            *(replace(self.f,seq=i+2,motion_ms=ms,**state) for i,(ms,state,_) in enumerate(frames)),
            replace(self.f,top_page="pageGetPetEgg",motion_ms=end_ms),self.f]
        samples = [current, *(replace(current,ms=ms,**obs) for ms,_,obs in frames),
                   replace(done,hint=("pageGetPetEgg",850,900)),replace(done,ms=end_ms+100)]
        clock = []
        def read(frame):
            sample = samples.pop(0)
            clock.append(sample.ms)
            return sample
        feed.sample.side_effect = read
        events = []
        self.driver.key.side_effect = lambda key: events.append((clock[-1],chr(key)))
        self.driver.click.return_value = True
        self.assertIs(eggs.collect(mover,feed,egg,1,self.f),self.f)
        self.driver.click.assert_called_once()
        self.driver.transfer.assert_not_called()
        return events

    def test_keeps_retrying_same_egg_after_ignored_f_and_stops_on_receipt(self):
        # More presses than the chest limit. Every retry needs a live selection.
        frames = [(ms,{}, {}) for ms in range(1100,8301,100)]
        frames += [(8400,{},{"complete":{17}}),(9300,{},{}),(9600,{},{})]
        self.assertEqual(self.replay_receipt(frames),[(ms,"F") for ms in range(1000,8201,800)])

    def test_no_f_during_animation_or_wrong_selection_and_retry_on_return(self):
        events = self.replay_receipt([
            (1200,{},{}),(1800,{},{"ready":0}),(2200,{},{"ready":0}),
            (2350,{},{"ready":18}),(2500,{},{"ready":18}),
            (2700,{"grounded":False},{}),(2900,{"mount":6},{}),
            (3100,{"walk_enabled":False},{}),(3300,{"walk_enabled":False},{}),
            (3500,{},{}),(3650,{},{}),(3800,{},{"ready":0}),(5200,{},{"ready":0})])
        self.assertEqual(events,[(1000,"F"),(3650,"F")])

    def test_repeated_f_does_not_renew_result_deadline(self):
        mover = Mock(d=self.driver, pickup=eggs.EggInput(self.egg, 1, last_press=1000))
        feed = Mock()
        now = [0]
        def advance(**kwargs):
            now[0] += 1
            feed.sample.return_value = replace(self.sample, ms=1000 + now[0] * 1000)
            self.assertLessEqual(now[0], 24)
            return self.f
        self.driver.wait.side_effect = advance
        with (patch.object(eggs.time, "monotonic", side_effect=lambda: now[0]),
              self.assertRaises(chests.PickupStalled)):
            eggs.finish_animation(mover, feed, self.egg, self.f)
        self.assertEqual(now[0], 24)
        self.assertGreater(mover.pickup.presses, 1)
        self.assertLess(mover.pickup.last_press, 23000)

    def test_last_partial_frame_keeps_egg_eligible_for_replay(self):
        mover = Mock(d=self.driver, pickup=eggs.EggInput(self.egg, 1, last_press=1000))
        feed = Mock()
        feed.sample.return_value = replace(self.sample, ms=24990)
        now = [0]
        def advance(**kwargs):
            if now[0]:
                self.assertLess(kwargs["timeout"], .02)
                raise kwargs["timeout_error"]("最后一帧")
            now[0] = 23.99
            return self.f
        self.driver.wait.side_effect = advance
        with (patch.object(eggs.time, "monotonic", side_effect=lambda: now[0]),
              self.assertRaises(chests.PickupStalled)):
            eggs.finish_animation(mover, feed, self.egg, self.f)
        self.driver.key.assert_not_called()

    def test_no_f_after_result_panel_even_if_feed_still_shows_egg(self):
        events = self.replay_receipt([(1300,{"top_page":"pageGetPetEgg"},{}),
                                      (2400,{},{}),(2700,{},{})])
        self.assertEqual(events,[(1000,"F")])

    def test_nearby_egg_uses_flight_before_dismount(self):
        mover = chests.Collector(Mock(),True,Mock()).mover(self.driver)
        mover.pickup = eggs.EggInput(self.egg, 1)
        mover.go = Mock()
        f = replace(self.f, foot_sweep=True, z=-12)
        mover.fly(f, self.egg.point, ())
        mover.go.assert_called_once_with(f, self.egg.point, air_only=True)

    def test_egg_landing_cylinder_uses_feet_and_independent_bounds(self):
        p = eggs.EggInput(self.egg,1)
        for x,y,dz,ok in [(1.8,5,0,True),(0,0,1.8,True),(1.81,2.33,0,False),(2,5,0,False),
                           (1.629,2.85,.128,True),(0,0,0,True),(.8,1,0,True),(.81,1,0,True),
                           (1.5,2,1.5,False),(2.01,1,0,False),(0,5.01,0,False),(0,-.01,0,False)]:
            f = replace(self.f,mount=6,x=21,y=85,foot_sweep=True,
                        mount_feet=(x,100+y,1+dz))
            self.assertEqual(p.can_land(f,self.sample),ok,(x,y,dz))
            self.assertEqual(p.can_land(f,replace(self.sample,ready=0)),ok)
            mimic = chests.Chest(100,17,"ChestEnemies",0,100,1)
            selection = replace(self.sample,active={17:mimic})
            self.assertEqual(chests.PickupInput(mimic,1).can_land(f,selection),
                             .8**2 < x*x+dz*dz <= 4 and 0 <= y <= 5)
        self.assertFalse(p.can_land(replace(self.f,mount=6),replace(self.sample,active={})))

    def test_tree_arrival_checks_support_after_braking_without_centering_or_prompt(self):
        feed = Mock()
        s = replace(self.sample,ready=0)
        feed.sample.side_effect=[s,s,s,s,replace(s,ms=1500,ready=17)]
        mover = chests.Collector(feed,True,Mock()).mover(self.driver)
        mover.pickup = eggs.EggInput(self.egg,3)
        mover.pickup_feed = feed
        mover.fixed_pickup = True
        mover.keys = Mock()
        mover.used_forward = True
        f = replace(self.f,mount=6,foot_sweep=True,mount_speed=9,
                    mount_feet=(1.49,102.33,1),grounded=False)
        stopped = replace(f, motion_ms=1100, mount_speed=0)
        stable = replace(stopped, motion_ms=1300)
        self.driver.wait.side_effect = [stopped, stable]
        mover.passage_query = Mock(return_value=(stable, [chests.XYZ(*stable.mount_feet)]))
        mover.dismount = Mock(return_value=replace(self.f,motion_ms=1400))
        self.assertTrue(mover.fixed_interaction(f))
        with patch("eggs.finish_animation",return_value=self.f):
            self.assertIs(eggs.collect(mover,feed,self.egg,3,f),self.f)
        mover.dismount.assert_called_once()
        self.assertIs(mover.dismount.call_args.kwargs["arrival"],stable)
        self.assertEqual(mover.passage_query.call_args.args[-1], "PERCH")
        self.assertEqual(len(mover.passage_query.call_args.args[1]), 3)
        self.assertEqual([chr(c.args[0]) for c in self.driver.key.call_args_list],["W","F"])
        self.assertEqual(self.driver.wait.call_count, 2)
        self.driver.pause.assert_not_called()
        self.assertTrue(all(not c.args for c in mover.keys.call_args_list))

    def test_unrelated_or_mounted_selection_never_presses_f(self):
        mover = Mock()
        p = eggs.EggInput(self.egg,1)
        for f in [replace(self.f,mount=6),replace(self.f,grounded=False),replace(self.f,swimming=True)]:
            p.press(mover,self.sample,f)
        p.press(mover,replace(self.sample,ready=18),self.f)
        p.press(mover,replace(self.sample,active={17:replace(self.egg,kind="EggPlain")}),self.f)
        mover.d.key.assert_not_called()

    def test_egg_startup_home_once_before_navigation(self):
        import tracker
        for scheduled in (False, True):
            token = "scheduled" if scheduled else "b"*32
            args = ["tracker.py", "0", "--eggs", token, "EggRare"]
            if scheduled:
                args.append("--scheduled")
            with (patch("sys.argv", args), patch("tracker.release_crossing"),
                  patch("tracker.route_preview.clear_plan"), patch("home_idle.HomeCheck") as manager,
                  patch("home_idle.checkpoint") as check):
                with tracker.sweep_session(self.driver, scheduled=scheduled, home=True, pause_on_finish=False):
                    check.assert_called_once_with(self.driver, "奇波蛋扫荡启动")
                check.assert_called_once()
                manager.return_value.close.assert_called_once()

    def test_worker_filters_both_worlds_and_rechecks_after_transfer(self):
        second = replace(self.egg,world=101)
        remote = {17:second,22:replace(second,kind="EggPlain",id=22)}
        a = replace(self.sample,remote=remote)
        b = replace(self.sample,active=remote)
        f, g = self.f,replace(self.f,world=101)
        driver = self.driver
        def route(w,items):
            self.assertEqual(set(items),{17})
            return [eggs.sweep.Leg(items[17].point,0,77)],{}
        def collect(mover,feed,egg,number,frame):
            self.assertEqual(egg.world,frame.world)
            return frame
        with (patch("model.read",return_value=f),patch("eggs.route",side_effect=route),
              patch("eggs.collect",side_effect=collect) as calls,
              patch("home_idle.checkpoint",return_value=None) as check,
              patch("eggs.snapshot",side_effect=[(f,a),(f,a),(f,a),(g,b),(g,b)])):
            count = eggs.run_worlds(driver,Mock(),("EggRare",),Mock(),Mock())
        self.assertEqual(count,2)
        self.assertEqual(check.call_count,2)
        self.assertEqual([c.args[2].world for c in calls.call_args_list],[100,101])
        # The first egg already has a live local prompt. Only cross-map travel is needed.
        self.assertEqual([c.args[0].world for c in driver.transfer.call_args_list],[101])

    def test_scheduled_egg_primary_prepares_insertions_then_rechecks(self):
        d = self.driver
        mixed = d.mixed
        mixed.enabled = True
        f = replace(self.f,z=-20,foot_sweep=True)
        s = replace(self.sample,ready=0,remote={})
        node = replace(self.egg.point,z=-20)
        mixed.prepare_leg.return_value = f,None
        with (patch("model.read",return_value=f),
              patch("eggs.route",return_value=([eggs.sweep.Leg(self.egg.point,0,77)],{77:node})),
              patch("eggs.snapshot",return_value=(f,s)),patch("eggs.EggFeed") as reader,
              patch("home_idle.checkpoint",return_value=None) as check,
              patch("eggs.rotation.load"),patch("eggs.approach",return_value=f) as approach):
            self.assertEqual(eggs.execute(d,"scheduled",["EggRare"],Mock()),1)
            check.assert_called_once_with(d,"奇波蛋扫荡 · #1 拾取完成")
            self.assertEqual(mixed.bind.call_args.args[2],{17:"100:e17"})
            self.assertEqual(mixed.prepare_leg.call_args.args[3].key,(100,"奇波蛋扫荡",17))
            self.assertIs(approach.call_args.args[1],reader.return_value.__enter__.return_value)
            d.transfer.assert_not_called()

    def test_stalled_on_node_retransfers_once_and_continues(self):
        f = replace(self.f,z=-30,foot_sweep=True)
        sample = replace(self.sample,ready=0,remote={})
        node = replace(self.egg.point,z=-30)
        for fail_twice in (False, True):
            self.driver.reset_mock()
            outcomes = [chests.ChestFlightStalled("起步失败"), eggs.RetrySegment("不可达") if fail_twice else f]
            with (patch("model.read",return_value=f),
                  patch("eggs.route",return_value=([eggs.sweep.Leg(self.egg.point,0,77)],{77:node})),
                  patch("eggs.snapshot",return_value=(f,sample)),
                  patch("eggs.chests.recovery_node",return_value=77),
                  patch("home_idle.checkpoint",return_value=None) as check,
                  patch("eggs.approach",side_effect=outcomes) as approach):
                self.assertEqual(eggs.run_worlds(self.driver,Mock(),("EggRare",),Mock(),Mock()),int(not fail_twice))
                self.driver.transfer.assert_called_once_with(self.egg.point,f,77)
                self.assertEqual(approach.call_count,2)
                self.assertEqual(check.call_count,int(not fail_twice))

    def test_stalled_on_top_retransfers_once_and_continues(self):
        f = replace(self.f,z=1,y=101.1,foot_sweep=True)
        sample = replace(self.sample,ready=0,remote={})
        node = replace(self.egg.point,z=-30)
        for fail_twice in (False, True):
            self.driver.reset_mock()
            outcomes = [chests.PickupStalled("交互超时"), eggs.RetrySegment("不可达") if fail_twice else f]
            with (patch("model.read",return_value=f),
                  patch("eggs.route",return_value=([eggs.sweep.Leg(self.egg.point,0,77)],{77:node})),
                  patch("eggs.snapshot",return_value=(f,sample)),
                  patch("eggs.chests.recovery_node",return_value=77),
                  patch("home_idle.checkpoint",return_value=None) as check,
                  patch("eggs.approach",side_effect=outcomes) as approach):
                self.assertEqual(eggs.run_worlds(self.driver,Mock(),("EggRare",),Mock(),Mock()),int(not fail_twice))
                self.driver.transfer.assert_called_once_with(self.egg.point,f,77)
                self.assertEqual(approach.call_count,2)
                self.assertEqual(check.call_count,int(not fail_twice))

    def test_launch_has_separate_worker_mode(self):
        with (TemporaryDirectory() as folder,patch.object(launch,"game_pid",return_value=1),
              patch.object(launch,"is_elevated",return_value=False),
              patch.object(launch,"LOG",Path(folder)/"out.log"),
              patch.object(launch,"CANCEL",Path(folder)/"stop"),
              patch.object(launch.shell,"ShellExecuteEx",return_value={"hProcess":1}) as run):
            token="b"*32
            launch.start(None,egg_route=(token,("EggRare","EggSpecial")))
        args=run.call_args.kwargs["lpParameters"]
        self.assertIn("--eggs "+token+" EggRare,EggSpecial",args)
        self.assertNotIn("--chests",args)
        self.assertNotIn("--test",args)
