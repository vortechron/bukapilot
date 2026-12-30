"""Follow behaviour of the Proton X50 FL and S70.

The drives run the real planner, solver, pedal control and CAN command against a simple
car with a delayed pedal. That car is an assumption, not a fit to drive logs.
"""
import sys
from collections import deque
from types import SimpleNamespace

import numpy as np
import pytest

import cereal.messaging as messaging
from cereal import car
from opendbc.can import CANParser
from opendbc.car import Bus
from opendbc.car.honda.interface import CarInterface as HondaInterface
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.proton.interface import CarInterface
from opendbc.car.proton.values import CAR as PROTON, DBC
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls.conditional_experimental_mode import ConditionalExperimentalMode
from openpilot.selfdrive.controls.lib import longitudinal_planner
from openpilot.selfdrive.controls.lib.close_follow import (CATCH_UP_GAP_COST, GAP_COST, SOFT_STOP_ACCEL, LeadFilter, SteadyLead, get_follow_gap,
                                                           get_gap_cost)
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState

PLAN_FRAMES = round(DT_MDL / DT_CTRL)
BAR_1 = get_follow_gap(0)
S70 = CarInterface.get_non_essential_params(PROTON.PROTON_S70)
CIVIC = HondaInterface.get_non_essential_params(HONDA.HONDA_CIVIC)


class Drive:
  def __init__(self, monkeypatch, bar=1, speed=25.0, gap=None, fingerprint=PROTON.PROTON_S70, pedal_delay=0.35, pedal_lag=0.25):
    CP = CarInterface.get_non_essential_params(fingerprint)
    self.t = 0.0
    monkeypatch.setattr(longitudinal_planner, "time", SimpleNamespace(monotonic=lambda: self.t))
    self.CI = CarInterface(CP)
    self.planner = longitudinal_planner.LongitudinalPlanner(CP, init_v=speed)
    self.control = LongControl(CP)
    self.parser = CANParser(DBC[fingerprint][Bus.pt], [("ACC_CMD", 0)], 0)
    self.buttons = CANParser(DBC[fingerprint][Bus.pt], [("ACC_BUTTONS", 0)], 2)
    self.resumed = False
    self.speed, self.accel, self.slope = speed, 0.0, 0.0
    self.gap = get_follow_gap(bar - 1).at(speed) if gap is None else gap
    self.pedal = deque([0.0] * round(pedal_delay / DT_CTRL), maxlen=round(pedal_delay / DT_CTRL))
    self.pedal_lag = pedal_lag
    self.lead_speed_before = None

    names = ("radarState", "carState", "carControl", "controlsState", "selfdriveState", "liveParameters", "modelV2")
    self.sm = {name: getattr(messaging.new_message(name), name) for name in names}
    self.sm["selfdriveState"].personality = bar - 1
    self.sm["selfdriveState"].enabled = True
    self.sm["controlsState"].longControlState = LongCtrlState.pid
    self.sm["carControl"].orientationNED = [0.0, 0.0, 0.0]
    self.set_model(throttle_prob=1.0)
    self.CC = car.CarControl.new_message(longActive=True)
    self.CI.CS.out = self.sm["carState"]
    self.CI.CS.stock_acc_cmd_values = dict.fromkeys(("CMD", "ACC_REQ", "SET_ME_X6A", "STANDSTILL_REQ", "STATIONARY", "UNKNOWN1", "MOTION_CONTROL",
                                                     "ACCEL_ALLOWED", "BRAKE_ENGAGED", "RISING_ENGAGE"), 0)

  def set_model(self, throttle_prob):
    self.sm["modelV2"].meta.disengagePredictions.gasPressProbs = [throttle_prob] * 6

  def plan(self, lead_speed, visible=True, lead_accel=0.0, cruise=33.0):
    seen = (self.gap, lead_speed, lead_accel) if visible else None
    return self.plan_with(seen, seen, cruise=cruise)

  def plan_with(self, *leads, cruise=33.0):
    """leads: gap, speed and accel in each lead slot, or None."""
    CS = self.sm["carState"]
    CS.vEgo, CS.aEgo, CS.vCruise, CS.standstill = self.speed, self.accel, cruise * 3.6, self.speed < 0.01
    for slot, seen in zip((self.sm["radarState"].leadOne, self.sm["radarState"].leadTwo), leads, strict=True):
      slot.status, slot.modelProb = seen is not None, float(seen is not None)
      slot.dRel, slot.vLead, slot.aLeadK = map(float, seen or (0.0, 0.0, 0.0))
      slot.vRel, slot.aLeadTau = slot.vLead - self.speed, 0.3
    self.planner.update(self.sm)
    return self.planner.output_a_target

  def run(self, seconds, lead, camera=lambda t, seen: (seen, seen), noise=None, cruise=33.0, until_stopped=False):
    """lead(t) is the speed of the car ahead, camera(t, seen) what each of the two lead slots shows of it.
    Returns columns t, gap, speed, accel, CAN command, lead speed."""
    rows = []
    for frame in range(round(seconds / DT_CTRL)):
      t = frame * DT_CTRL
      lead_speed = lead(t)
      if frame % PLAN_FRAMES == 0:
        speed_noise = 0.0 if noise is None else noise[frame // PLAN_FRAMES]
        self.plan_with(*camera(t, (self.gap, lead_speed + speed_noise, (lead_speed - lead(t - 0.2)) / 0.2)), cruise=cruise)
      self.sm["carState"].vEgo, self.sm["carState"].aEgo = self.speed, self.accel + self.slope
      self.CC.actuators.accel = float(self.control.update(True, self.sm["carState"], self.planner.output_a_target,
                                                          self.planner.output_should_stop, (-3.5, 2.0)))
      # At a stop the car's own ACC holds the brake until it sees a RESUME press, then pulls away.
      self.sm["carState"].standstill = self.speed == 0.0
      self.CI.CS.cruise_standstill = self.speed == 0.0 and not self.resumed
      self.CI.CS.stock_acc_cmd_values["CMD"] = 12 if self.resumed else -20
      _, can_sends = self.CI.apply(self.CC.as_reader(), 0)
      self.parser.update([(int(self.t * 1e9), can_sends)])
      self.resumed = self.speed == 0.0 and (self.resumed or bool(self.buttons.update([(int(self.t * 1e9), can_sends)])))
      cmd = self.parser.vl["ACC_CMD"]["CMD"]

      asked = self.pedal[0]
      self.pedal.append(cmd / 16 if cmd >= 0 else cmd / 23)
      self.accel += DT_CTRL / (self.pedal_lag + DT_CTRL) * (asked - self.accel)
      before, self.speed = self.speed, max(self.speed + (self.accel + self.slope) * DT_CTRL, 0.0)
      if self.speed == 0.0:
        self.accel = max(self.accel, 0.0)
      self.gap += (lead_speed - (before + self.speed) / 2) * DT_CTRL
      self.t += DT_CTRL
      rows.append((t, self.gap, self.speed, self.accel, cmd, lead_speed))
      if until_stopped and self.speed == 0.0:
        break
    return np.array(rows).T


def knots(*points):
  x, y = zip(*points, strict=True)
  return lambda t: float(np.interp(t, x, y))


def no_lead(t, seen):
  return None, None


@pytest.mark.parametrize("speed", [6.0, 14.0, 25.0])
@pytest.mark.parametrize("bar,t_follow,stop_distance", [(1, 0.8, 5.5), (2, 0.95, 6.2), (3, 1.18, 7.2)])
def test_gap_by_bar(monkeypatch, bar, t_follow, stop_distance, speed):
  drive = Drive(monkeypatch, bar, speed)
  drive.gap += 5.0
  _, gap, *_ = drive.run(40.0, lambda t: speed)
  assert gap[-1] == pytest.approx(t_follow * speed + stop_distance, abs=0.6)


@pytest.mark.parametrize("slope", [0.3, -0.3])
def test_hill_does_not_move_the_gap(monkeypatch, slope):
  drive = Drive(monkeypatch, speed=10.0)
  drive.slope = slope  # m/s^2, a 3 percent hill
  _, gap, *_ = drive.run(40.0, lambda t: 10.0)
  assert np.abs(gap - BAR_1.at(10.0)).max() < 2.2
  assert gap[-1] == pytest.approx(BAR_1.at(10.0), abs=0.3)


def test_other_proton_keeps_the_stock_gap(monkeypatch):
  drive = Drive(monkeypatch, bar=1, speed=25.0, gap=40.0, fingerprint=PROTON.PROTON_X50)
  _, gap, *_ = drive.run(40.0, lambda t: 25.0)
  assert gap[-1] == pytest.approx(1.25 * 25.0 + 7.0, abs=1.0)


@pytest.mark.parametrize("lead,stock", [
  (19.0, [-0.022, -0.082, -0.159, -0.268, -0.316]),
  (15.0, [-0.484, -1.052, -1.352, -1.474, -1.32]),  # fast enough for Kommu's extra brake
])
def test_other_proton_keeps_the_stock_plan(monkeypatch, lead, stock):
  drive = Drive(monkeypatch, bar=1, speed=20.0, gap=30.0, fingerprint=PROTON.PROTON_X50)
  asked = []
  for _ in range(40):
    asked.append(drive.plan(lead))
    drive.t += DT_MDL
  assert [asked[i] for i in (0, 4, 9, 19, 39)] == pytest.approx(stock, abs=0.01)


def test_gentle_slowdown_stays_gentle(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0)
  t, gap, speed, accel, _, lead = drive.run(40.0, knots((5, 14), (8, 11), (11, 11), (15, 14)))
  assert accel.min() > -1.15  # the car ahead brakes at 1.0
  assert speed.min() > lead.min() - 0.4  # does not fall back
  assert speed.max() < 14.6  # does not race to catch up
  assert (gap - BAR_1.at(speed)).max() < 3.0
  assert gap.min() > 9.0


CITY_LEADS = {
  "stops_in_two_steps": knots((5, 14), (8, 9), (10, 9), (15, 0), (20, 0), (27, 10)),
  "taps_three_times": knots((5, 14), (7, 11), (9, 12), (11, 9), (14, 11), (16, 7), (21, 12)),
  "goes_again_at_the_light": knots((5, 14), (13, 2), (15, 2), (22, 12)),
}


@pytest.mark.parametrize("lead,hardest", [("stops_in_two_steps", 2.0), ("taps_three_times", 2.0), ("goes_again_at_the_light", 1.66)])
def test_city_slowdowns_do_not_add_up_to_a_hard_brake(monkeypatch, lead, hardest):
  drive = Drive(monkeypatch, speed=14.0)
  _, gap, speed, accel, _, _ = drive.run(45.0, CITY_LEADS[lead])
  assert -accel.min() < hardest  # the car ahead brakes at 1.7 to 2.0
  assert (gap - (0.6 * speed + 4.0)).min() > 0.0


@pytest.mark.parametrize("speed,lead,gap,hardest,closest", [(20.0, 14.0, 90.0, 0.5, 16.2), (28.0, 17.0, 110.0, 1.5, 18.6), (10.0, 0.0, 80.0, 1.13, 3.5)])
def test_slower_car_far_ahead_does_not_slam_the_brake(monkeypatch, speed, lead, gap, hardest, closest):
  drive = Drive(monkeypatch, speed=speed, gap=gap)
  _, gap, speed, accel, _, _ = drive.run(40.0, lambda t: lead, cruise=speed)
  assert -accel.min() < hardest
  assert speed.min() > lead - 0.4
  assert gap.min() > closest


def test_brakes_along_with_the_lead(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0)
  for _ in range(40):
    drive.plan(14.0)
  asked = [drive.plan(14.0 - 0.05 * frame, lead_accel=-1.0) for frame in range(1, 7)]
  assert asked[-1] < -0.45


def test_does_not_brake_along_with_a_lead_still_far_ahead(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0, gap=30.0)
  for _ in range(40):
    drive.plan(14.0, cruise=14.0)
  asked = [drive.plan(14.0 - 0.05 * frame, lead_accel=-1.0, cruise=14.0) for frame in range(1, 15)]
  assert asked[-1] > -0.15


def test_does_not_copy_the_leads_gas_when_too_close(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0, gap=10.0)
  for _ in range(40):
    drive.plan(14.0, lead_accel=1.0)
  assert drive.planner.output_a_target < 0.2


def test_car_that_squeezes_in_and_stops_is_not_hit(monkeypatch):
  drive = Drive(monkeypatch, speed=6.0)
  drive.run(3.0, lambda t: 6.0)
  drive.gap = 5.5
  _, gap, speed, _, _, _ = drive.run(15.0, knots((1, 3.5), (3, 0)))
  assert speed[-1] == 0.0
  assert gap.min() > 1.0


def test_closes_up_after_the_lead_pulls_away(monkeypatch):
  drive = Drive(monkeypatch, speed=4.0)
  t, gap, speed, accel, _, _ = drive.run(45.0, knots((5, 4), (12, 12)))
  extra = gap - BAR_1.at(speed)
  assert extra.max() < 5.8
  assert t[extra > 3.0][-1] < 12.0 + 6.0
  assert speed.max() < 12.6  # does not race to catch up
  assert accel[t > 5.0].min() > -0.25


def test_near_second_lead_stops_the_catch_up():
  far, near = SteadyLead(True, 30.0, 12.0), SteadyLead(True, 12.0, 10.0)
  assert get_gap_cost([far, far], 10.0, BAR_1) == CATCH_UP_GAP_COST
  assert get_gap_cost([far, near], 10.0, BAR_1) == get_gap_cost([near, far], 10.0, BAR_1) == GAP_COST


@pytest.mark.parametrize("before,after", [(25.0, 19.4), (16.7, 25.0)])
def test_new_set_speed_on_an_open_road_is_smooth(monkeypatch, before, after):
  drive = Drive(monkeypatch, speed=before)
  drive.run(5.0, lambda t: before, no_lead, cruise=before)
  t, _, speed, accel, _, _ = drive.run(25.0, lambda t: before, no_lead, cruise=after)
  jerk = np.convolve(np.gradient(accel, DT_CTRL), np.ones(20) / 20, "same")
  assert np.abs(jerk).max() < 2.0
  assert t[np.abs(speed - after) > 0.5][-1] < 11.0


def test_does_not_make_the_lead_swing_bigger(monkeypatch):
  period = 11.0
  drive = Drive(monkeypatch, speed=12.0)
  t, _, speed, _, _, lead = drive.run(55.0, lambda t: 12.0 + 0.6 * np.sin(2 * np.pi * t / period))
  settled = t >= 2 * period
  swing = [abs(np.mean((x[settled] - x[settled].mean()) * np.exp(-2j * np.pi * t[settled] / period))) for x in (speed, lead)]
  assert swing[0] < 1.15 * swing[1]


def test_camera_noise_does_not_tap_the_brake(monkeypatch):
  white, noise = np.random.default_rng(3).standard_normal(1200), [0.0]
  for w in white:
    noise.append(noise[-1] + DT_MDL / (0.5 + DT_MDL) * (w - noise[-1]))
  drive = Drive(monkeypatch, speed=25.0)
  _, _, _, _, cmd, _ = drive.run(60.0, lambda t: 25.0, noise=0.2 * np.array(noise) / np.std(noise))
  assert np.sum(np.diff((cmd < 0).astype(int)) == 1) <= 10


def test_stop_is_short_and_soft(monkeypatch):
  drive = Drive(monkeypatch, speed=15.0)
  _, gap, speed, accel, _, _ = drive.run(40.0, knots((5, 15), (12.5, 0)), until_stopped=True)
  assert speed[-1] == 0.0
  assert 3.0 < gap[-1] < 5.0
  assert accel[-10] > -0.65


@pytest.mark.parametrize("pedal_delay,pedal_lag,lead_brake,room", [(0.35, 0.25, 3.0, 4.0), (0.45, 0.35, 3.4, 1.2)])
def test_hard_stop_uses_the_full_brake(monkeypatch, pedal_delay, pedal_lag, lead_brake, room):
  drive = Drive(monkeypatch, speed=25.0, pedal_delay=pedal_delay, pedal_lag=pedal_lag)
  _, gap, speed, _, cmd, _ = drive.run(40.0, knots((5, 25), (5 + 25 / lead_brake, 0)), until_stopped=True)
  assert speed[-1] == 0.0
  assert cmd.min() < -3.0 * 23
  assert gap.min() > room


@pytest.mark.parametrize("bar,quick", [(1, 1.6), (2, 1.6), (3, 3.6)])
def test_stop_and_go(monkeypatch, bar, quick):
  drive = Drive(monkeypatch, bar, speed=9.0)
  lead = knots((3, 9), (9, 0), (15, 0), (21, 8), (24, 8), (29, 0), (35, 0), (40, 6), (50, 6))
  t, gap, speed, accel, _, lead_speed = drive.run(50.0, lead)
  for goes_at in (15.0, 35.0):
    assert speed[t < goes_at][-1] == 0.0
    assert gap[t < goes_at][-1] == pytest.approx(get_follow_gap(bar - 1).stop_distance, abs=0.8)
    assert t[(t > goes_at) & (speed > 0.3)][0] - goes_at < quick
  following = (t > 17.0) & (t < 24.0) | (t > 37.0)
  assert (speed - lead_speed)[following].max() < 1.0
  assert accel[following].min() > -0.3


def test_moves_off_soon_when_the_lead_creeps_away(monkeypatch):
  drive = Drive(monkeypatch, speed=9.0)
  t, _, speed, *_ = drive.run(20.0, knots((3, 9), (9, 0), (15, 0), (31, 8)))
  assert t[(t > 15.0) & (speed > 0.3)][0] - 15.0 < 2.0


@pytest.mark.parametrize("speed,slower,gap,hardest,closest", [
  (30.0, 6.0, 15.0, 3.1, 4.0), (25.0, 3.0, 18.0, 1.5, 10.0), (20.0, 2.0, 15.0, 1.0, 9.0), (14.0, 3.0, 12.0, 1.85, 5.0),
])
def test_cut_in_does_not_slam_the_brake(monkeypatch, speed, slower, gap, hardest, closest):
  drive = Drive(monkeypatch, speed=speed)
  drive.run(3.0, lambda t: speed, cruise=speed)
  drive.gap = gap
  _, gap, _, accel, _, _ = drive.run(15.0, lambda t: speed - slower, cruise=speed)
  assert -accel.min() < hardest
  assert gap.min() > closest


@pytest.mark.parametrize("speed,sees", [(13.9, 40.0), (20.0, 75.0)])
def test_stopped_car_seen_late_is_not_hit(monkeypatch, speed, sees):
  drive = Drive(monkeypatch, speed=speed, gap=sees + 20.0)
  _, gap, speed, _, _, _ = drive.run(20.0, lambda t: 0.0, lambda t, seen: (seen, seen) if drive.gap < sees else (None, None), cruise=speed)
  assert speed[-1] == 0.0
  assert gap.min() > 2.0


@pytest.mark.parametrize("speed,gap", [(1.5, 2.5), (2.0, 3.0), (3.0, 4.5)])
def test_switched_on_while_rolling_at_a_stopped_car(monkeypatch, speed, gap):
  drive = Drive(monkeypatch, speed=speed, gap=gap)
  _, gap, speed, _, _, _ = drive.run(10.0, lambda t: 0.0)
  assert speed[-1] == 0.0
  assert gap.min() > 0.65


@pytest.mark.parametrize("slope,speed,stop_s,closest", [(0.8, 8.0, 5.0, 2.0), (1.2, 6.0, 3.0, 1.0)])
def test_stops_on_a_steep_downhill(monkeypatch, slope, speed, stop_s, closest):
  drive = Drive(monkeypatch, speed=speed)
  drive.slope = slope
  _, gap, speed, _, _, _ = drive.run(30.0, knots((5, speed), (5 + stop_s, 0)), until_stopped=True)
  assert speed[-1] == 0.0
  assert gap.min() > closest


def test_mild_cut_in_gets_no_more_brake_than_planned(monkeypatch):
  drive = Drive(monkeypatch, speed=8.0, gap=7.0)
  for _ in range(40):
    drive.plan(8.0, visible=False, cruise=8.0)
  for _ in range(10):
    assert drive.plan(7.2, cruise=8.0) > drive.planner.a_desired_trajectory.min() - 0.02


def test_failed_plan_does_not_press_the_brake(monkeypatch):
  drive = Drive(monkeypatch, speed=5.0, gap=60.0)
  for _ in range(40):
    drive.plan(9.0)
  assert drive.planner.output_a_target > 1.0
  monkeypatch.setattr(drive.planner.mpc, "run", drive.planner.mpc.reset)
  assert drive.plan(9.0) == 0.0
  assert not drive.planner.output_should_stop


def test_plan_forgets_old_requests_when_switched_off(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0, gap=12.0)
  for _ in range(40):
    drive.plan(14.0, visible=False)
  drive.sm["controlsState"].longControlState = LongCtrlState.off
  assert drive.plan(14.0) > -0.5  # still counting the old gas would ask for -2


@pytest.mark.parametrize("pedal,speed,slower,gap,hardest", [(-2.0, 25.0, 3.0, 23.0, 1.8), (1.0, 14.0, 2.0, 10.0, 1.5)])
def test_takes_over_softly_from_the_drivers_pedal(monkeypatch, pedal, speed, slower, gap, hardest):
  drive = Drive(monkeypatch, speed=speed, gap=gap)
  drive.accel = pedal
  drive.sm["controlsState"].longControlState = LongCtrlState.off
  for _ in range(40):
    asked = drive.plan(speed - slower)
  assert -asked < hardest


@pytest.mark.parametrize("gap,goes", [(4.0, False), (6.5, False), (9.0, True)])
def test_creeps_up_only_when_the_lead_leaves_room(monkeypatch, gap, goes):
  drive = Drive(monkeypatch, speed=0.0, gap=gap)
  for _ in range(40):
    drive.plan(0.0)
  assert drive.planner.output_should_stop != goes


@pytest.mark.parametrize("speed,all_lost,seconds", [(1.0, True, 3.0), (10.0, True, 1.5), (1.0, False, 0.3), (10.0, False, 0.3)])
def test_lost_lead_is_remembered_for_a_moment(speed, all_lost, seconds):
  camera = LeadFilter()
  camera.update(SteadyLead(True, 20.0, 4.0), speed, False)
  leads = [camera.update(SteadyLead(), speed, all_lost) for _ in range(100)]
  assert sum(lead.status for lead in leads) * DT_MDL == pytest.approx(seconds, abs=1.5 * DT_MDL)
  assert leads[4].dRel == pytest.approx(20.0 + (4.0 - speed) * 5 * DT_MDL)


def test_lead_that_turned_off_is_soon_forgotten(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0)
  far = (60.0, 14.0, 0.0)
  for _ in range(40):
    drive.plan_with((12.0, 12.0, 0.0), far)
  for _ in range(12):
    drive.plan_with(None, far)
  assert drive.planner.output_a_target > 0.3


def test_closer_car_counts_at_once():
  camera = LeadFilter()
  camera.update(SteadyLead(True, 40.0, 20.0), 20.0, False)
  lead = camera.update(SteadyLead(True, 15.0, 15.0), 20.0, False)
  assert (lead.dRel, lead.vLead) == (15.0, 15.0)


@pytest.mark.parametrize("bad_frames,hardest", [(1, -1.0), (2, -4.0)])
def test_one_bad_camera_frame_is_not_a_braking_lead(bad_frames, hardest):
  camera = LeadFilter()
  for a in [0.0] + [-4.0] * bad_frames:
    lead = camera.update(SteadyLead(True, 20.0, 14.0, a), 14.0, False)
  assert lead.aLeadK >= hardest
  assert (lead.aLeadK == pytest.approx(-4.0)) == (bad_frames > 1)


@pytest.mark.parametrize("blink", [
  lambda near, far: (None, far), lambda near, far: (None, None), lambda near, far: (far, near), lambda near, far: (far, far),
], ids=["one_lost", "both_lost", "swapped", "another_car"])
@pytest.mark.parametrize("gap,lead", [(60.0, knots((0, 0))), (None, knots((1, 14), (6, 0)))], ids=["stopped_car", "braking_car"])
def test_blinking_lead_keeps_the_brake(monkeypatch, blink, gap, lead):
  def closest(seen_every):
    def camera(t, near):
      far = (near[0] + 40.0, 14.0, 0.0)
      return blink(near, far) if round(t / DT_MDL) % seen_every else (near, far)
    _, gaps, speed, _, _, _ = Drive(monkeypatch, speed=14.0, gap=gap).run(15.0, lead, camera)
    assert speed[-1] == 0.0
    return gaps.min()
  assert closest(seen_every=3) > closest(seen_every=1) - 1.0


def test_broken_model_value_does_not_stick(monkeypatch):
  drive = Drive(monkeypatch, speed=14.0)
  for _ in range(40):
    drive.plan(14.0)
  asked = [drive.plan(float("nan")) for _ in range(3)]
  drive.gap -= 6.0
  asked += [drive.plan(12.0) for _ in range(20)]
  assert np.all(np.isfinite(asked))
  assert asked[-1] < -0.5


@pytest.mark.parametrize("gap,visible,experimental,goes", [
  (25.0, True, False, True), (25.0, False, False, False), (60.0, True, False, False), (25.0, True, True, False),
])
def test_model_may_not_hold_the_gas_behind_a_lead(monkeypatch, gap, visible, experimental, goes):
  drive = Drive(monkeypatch, speed=14.0, gap=gap)
  drive.set_model(throttle_prob=0.0)
  drive.sm["selfdriveState"].experimentalMode = experimental
  drive.sm["modelV2"].action.desiredAcceleration = 1.0
  for _ in range(40):
    drive.plan(16.0, visible=visible)
  assert (drive.planner.output_a_target > 0.3) == goes


def ask(control, a_target, seconds, a_ego, stop=False, active=True, v_ego=14.0, standstill=False, freeze=False):
  """What the pedal control sends while the car itself moves with a_ego."""
  CS = car.CarState.new_message(vEgo=v_ego, aEgo=a_ego, standstill=standstill)
  return [float(control.update(active, CS, a_target, stop, (-3.5, 2.0), freeze_integrator=freeze)) for _ in range(round(seconds / DT_CTRL))]


@pytest.mark.parametrize("CP,seconds,waits", [(S70, 0.5, True), (CIVIC, 0.1, False)])
def test_gives_the_car_time_to_answer_before_it_brakes_harder(CP, seconds, waits):
  control = LongControl(CP)
  ask(control, 0.0, 1.0, a_ego=0.0)
  assert (min(ask(control, -1.0, seconds, a_ego=0.0)) == pytest.approx(-1.0)) == waits
  assert ask(control, -1.0, 1.0, a_ego=0.0)[-1] < -1.2


def test_forgets_old_requests_when_switched_off():
  control = LongControl(S70)
  ask(control, -2.0, 1.0, a_ego=-2.0)
  ask(control, 0.0, 0.01, a_ego=0.0, active=False)
  assert ask(control, 0.0, 0.5, a_ego=0.0)[-1] == pytest.approx(0.0, abs=0.01)


def test_does_not_push_against_the_cars_own_brake():
  control = LongControl(S70)
  ask(control, 0.0, 1.0, a_ego=-2.0, freeze=True)
  assert ask(control, 0.0, 0.5, a_ego=-2.0)[-1] == pytest.approx(0.0, abs=0.01)


def test_gas_learned_on_a_climb_does_not_weaken_the_brake():
  control = LongControl(S70)
  assert ask(control, 0.0, 5.0, a_ego=-0.8)[-1] > 1.0
  assert ask(control, -0.3, 0.01, a_ego=-0.8)[-1] > 0.7
  assert ask(control, -1.0, 0.01, a_ego=-0.8)[-1] == pytest.approx(-1.0, abs=0.01)


@pytest.mark.parametrize("before", [-1.2, 0.0])
@pytest.mark.parametrize("standstill,hardest", [(False, -2.0), (True, -0.8)])
def test_soft_stop_presses_again_if_the_car_still_rolls(before, standstill, hardest):
  control = LongControl(S70)
  for _ in range(2):  # the second stop is as soft as the first
    ask(control, before, 1.0, a_ego=before, v_ego=0.6)
    asked = ask(control, 0.0, 8.0, a_ego=0.0, stop=True, v_ego=0.3, standstill=standstill)
    assert asked[65] == pytest.approx(SOFT_STOP_ACCEL, abs=0.01)
    assert min(asked[50:]) == asked[-1] == pytest.approx(hardest, abs=0.01)


def test_soft_stop_holds_more_brake_downhill():
  control = LongControl(S70)
  ask(control, -0.5, 3.0, a_ego=0.0, v_ego=0.6)
  assert max(ask(control, 0.0, 0.7, a_ego=0.0, stop=True, v_ego=0.3)) < SOFT_STOP_ACCEL - 0.3


def test_other_cars_keep_the_stock_stop():
  control = LongControl(CIVIC)
  ask(control, -3.0, 1.0, a_ego=-3.0)
  assert set(ask(control, 0.0, 1.0, a_ego=0.0, stop=True)) == {-3.0}


@pytest.mark.parametrize("close_follow,bar,toggle,switches", [
  (True, 1, True, False), (True, 1, False, False), (True, 2, False, False), (True, 3, False, False), (True, 2, True, True), (True, 3, True, True),
  (False, 1, True, True), (False, 2, False, True), (False, 3, False, True),
])
def test_who_may_switch_to_experimental_mode(close_follow, bar, toggle, switches):
  params = Params()
  params.put_bool("ConditionalExperimentalMode", toggle)
  params.put("LongitudinalPersonality", bar - 1)
  cem = ConditionalExperimentalMode(close_follow=close_follow)
  slow_lead = SimpleNamespace(status=True, vLead=2.0, vRel=-4.0)
  for _ in range(400):
    cem.update(SimpleNamespace(vEgo=6.0), slow_lead, messaging.new_message("modelV2").modelV2, SimpleNamespace(experimentalMode=False))
  assert params.get_bool("ExperimentalMode") == switches


@pytest.mark.parametrize("fingerprint,close_follow", [(PROTON.PROTON_S70, True), (PROTON.PROTON_X50, False)])
def test_control_process_knows_the_car(monkeypatch, fingerprint, close_follow):
  # modeld needs a camera library that is only built for the device.
  monkeypatch.setitem(sys.modules, "openpilot.selfdrive.modeld.modeld", SimpleNamespace(LAT_SMOOTH_SECONDS=0.0))
  from openpilot.selfdrive.controls.controlsd import Controls
  Params().put("CarParams", CarInterface.get_non_essential_params(fingerprint).to_bytes())
  assert Controls().cem.close_follow == close_follow
