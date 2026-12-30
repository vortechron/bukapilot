import pytest

from cereal import car
from opendbc.can import CANParser
from opendbc.car import Bus, DT_CTRL
from opendbc.car.proton.interface import CarInterface
from opendbc.car.proton.values import CAR, DBC

OTHER_CARS = (CAR.PROTON_X50, CAR.PROTON_X70, CAR.PROTON_X90)
STOCK_ACC_SIGNALS = ("CMD", "ACC_REQ", "SET_ME_X6A", "STANDSTILL_REQ", "STATIONARY", "UNKNOWN1", "MOTION_CONTROL", "ACCEL_ALLOWED", "BRAKE_ENGAGED",
                     "RISING_ENGAGE")


class Car:
  """The real CarController, read back from its own CAN messages."""

  def __init__(self, fingerprint=CAR.PROTON_S70):
    self.CI = CarInterface(CarInterface.get_non_essential_params(fingerprint))
    self.CS = self.CI.CS
    self.CS.out = car.CarState.new_message(vEgo=10.0)
    self.CS.stock_acc_cmd_values = dict.fromkeys(STOCK_ACC_SIGNALS, 0)
    self.sent = CANParser(DBC[fingerprint][Bus.pt], [("ACC_CMD", 0)], 0)
    self.buttons = CANParser(DBC[fingerprint][Bus.pt], [("ACC_BUTTONS", 0)], 2)
    self.frame = 0

  def step(self, accel, stock_cmd=0, long_active=True):
    self.CS.stock_acc_cmd = stock_cmd
    CC = car.CarControl.new_message(longActive=long_active)
    CC.actuators.accel = accel
    self.actuators, can_sends = self.CI.apply(CC.as_reader(), 0)
    self.frame += 1
    for parser in (self.sent, self.buttons):
      parser.update([(int(self.frame * DT_CTRL * 1e9), can_sends)])
    return self.sent.vl["ACC_CMD"]["CMD"]

  def hold(self, accel, seconds, **kwargs):
    return [self.step(accel, **kwargs) for _ in range(round(seconds / DT_CTRL))]


class TestProtonLongitudinal:
  def test_small_brake_has_to_add_up(self):
    sent = Car().hold(-0.1, 4.0)
    assert set(sent[:150]) == {0}
    assert sent[-1] == -2

  def test_brief_small_brake_is_dropped(self):
    c = Car()
    for _ in range(20):
      assert set(c.hold(-0.1, 0.5)) == {0}
      c.hold(0.1, 0.5)

  def test_real_brake_is_not_held_back(self):
    c = Car()
    assert c.step(-0.5) == -12
    assert set(c.hold(-0.1, 1.0)[2:]) == {-2}  # stays on the brake until the request is gone
    assert c.hold(0.0, 0.02)[-1] == 0

  @pytest.mark.parametrize("accel,stock_cmd,expected", [
    (0.5, -20, 8), (0.5, -30, 8),  # the car's own ACC only wants its wider gap
    (0.5, -60, -60), (-1.0, -60, -60), (0.5, -110, -110),  # it sees something we do not
    (-3.0, -60, -69), (0.5, 40, 8),
  ])
  def test_stock_hard_braking_is_a_floor(self, accel, stock_cmd, expected):
    c = Car()
    assert c.step(accel, stock_cmd) == expected
    assert c.CI.CC.stock_longitudinal_contributing == (expected == stock_cmd)

  def test_hardest_stock_brake_does_not_wrap(self):
    c = Car()
    assert c.step(0.5, stock_cmd=-140) == -138
    assert c.sent.vl["ACC_CMD"]["CMD_OFFSET1"] == c.sent.vl["ACC_CMD"]["CMD_OFFSET2"] == -138

  def test_nothing_is_sent_when_not_engaged(self):
    c = Car()
    assert c.step(-1.0, stock_cmd=-60, long_active=False) == 0
    assert not c.CI.CC.stock_longitudinal_contributing

  def test_motion_mode_matches_the_sent_command(self):
    c = Car()
    for accel in (1.0, 0.04, 0.02, 0.0, -0.01, -0.03, -0.3, -0.03, -0.01, 0.5):
      for cmd in c.hold(accel, 0.02):
        assert c.sent.vl["ACC_CMD"]["MOTION_CONTROL"] == (4 if cmd < 0 else 6 if cmd > 0 else 1)

  @pytest.mark.parametrize("accel", (1.0, -1.0))
  @pytest.mark.parametrize("fingerprint", (CAR.PROTON_S70, *OTHER_CARS))
  def test_reported_accel_is_the_sent_accel_on_every_frame(self, fingerprint, accel):
    c = Car(fingerprint)
    c.hold(accel, 0.1)
    for _ in range(4):
      c.step(accel)
      assert c.actuators.accel == pytest.approx(accel)

  @pytest.mark.parametrize("fingerprint", OTHER_CARS)
  def test_other_cars_send_the_plain_request(self, fingerprint):
    c = Car(fingerprint)
    assert c.step(-0.1, stock_cmd=-60) == round(-0.1 * 23)


class TestProtonResume:
  @pytest.mark.parametrize("fingerprint,bar,delay", [
    (CAR.PROTON_S70, 1, 0.5), (CAR.PROTON_S70, 2, 1.5), (CAR.PROTON_S70, 3, 3.1), (CAR.PROTON_X50, 1, 3.4), (CAR.PROTON_X50, 3, 3.4),
  ])
  def test_delay_by_bar(self, fingerprint, bar, delay):
    c = Car(fingerprint)
    c.CS.distance_val = bar
    c.CS.cruise_standstill = c.CS.out.standstill = True
    waited = 0
    while not c.buttons.vl["ACC_BUTTONS"]["RES_BUTTON"] and waited < 500:
      c.step(0.8)
      waited += 1
    assert waited * DT_CTRL == pytest.approx(delay, abs=0.05)

  def test_no_resume_while_the_plan_is_to_stay(self):
    c = Car()
    c.CS.cruise_standstill = c.CS.out.standstill = True
    c.hold(-0.35, 5.0)
    assert not c.buttons.vl["ACC_BUTTONS"]["RES_BUTTON"]


class TestProtonDistanceButton:
  def test_only_a_real_bar_counts_as_a_press(self):
    CS = Car().CS
    parsers = CS.get_can_parsers(CS.CP)
    seen = []
    for value in (1, 1, 0, 1, 7, 3, 3, 0, 3, 2):
      parsers[Bus.cam].vl["PCM_BUTTONS"]["SET_DISTANCE"] = value
      ret = CS.update(parsers)
      seen.append((len(ret.buttonEvents) > 0, ret.personality, CS.distance_val))
    assert [pressed for pressed, *_ in seen] == [False, False, False, False, False, True, False, False, False, True]
    assert [personality for _, personality, _ in seen] == [0, 0, -1, 0, -1, 2, 2, -1, 2, 1]
    assert [bar for *_, bar in seen] == [1, 1, 1, 1, 1, 3, 3, 3, 3, 2]
