from collections import deque

import numpy as np
from cereal import car
from opendbc.car.proton.values import CAR as PROTON
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib import close_follow
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N
from openpilot.common.pid import PIDController
from openpilot.selfdrive.modeld.constants import ModelConstants

CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]

LongCtrlState = car.CarControl.Actuators.LongControlState


def long_control_state_trans(CP, active, long_control_state, v_ego,
                             should_stop, brake_pressed, cruise_standstill):
  stopping_condition = should_stop
  starting_condition = (not should_stop and
                        not cruise_standstill and
                        not brake_pressed)
  started_condition = v_ego > CP.vEgoStarting

  if not active:
    long_control_state = LongCtrlState.off

  else:
    if long_control_state == LongCtrlState.off:
      if not starting_condition:
        long_control_state = LongCtrlState.stopping
      else:
        if starting_condition and CP.startingState:
          long_control_state = LongCtrlState.starting
        else:
          long_control_state = LongCtrlState.pid

    elif long_control_state == LongCtrlState.stopping:
      if starting_condition and CP.startingState:
        long_control_state = LongCtrlState.starting
      elif starting_condition:
        long_control_state = LongCtrlState.pid

    elif long_control_state in [LongCtrlState.starting, LongCtrlState.pid]:
      if stopping_condition:
        long_control_state = LongCtrlState.stopping
      elif started_condition:
        long_control_state = LongCtrlState.pid
  return long_control_state

class LongControl:
  def __init__(self, CP):
    self.CP = CP
    self.long_control_state = LongCtrlState.off
    self.pid = PIDController((CP.longitudinalTuning.kpBP, CP.longitudinalTuning.kpV),
                             (CP.longitudinalTuning.kiBP, CP.longitudinalTuning.kiV),
                             rate=1 / DT_CTRL)
    self.last_output_accel = 0.0
    self.close_follow = CP.carFingerprint == PROTON.PROTON_S70
    self.stopping_s = 0.0
    self.soft_stop_accel = close_follow.SOFT_STOP_ACCEL
    # The car answers a request this much later. Checked against the newest one instead, it always
    # looks like it brakes too little, and the correction piles up extra brake.
    self.requests = deque(maxlen=1 + (round(CP.longitudinalActuatorDelay / DT_CTRL) if self.close_follow else 0))

  def reset(self):
    self.pid.reset()
    self.requests.clear()

  def _soft_stop(self, standstill):
    if self.stopping_s == 0.0:
      # The integral knows how much brake this slope needs.
      self.soft_stop_accel = close_follow.SOFT_STOP_ACCEL + min(self.pid.i, 0.0)
    output_accel = min(self.last_output_accel, 0.0)
    if self.stopping_s < close_follow.SOFT_STOP_S:
      step = close_follow.SOFT_STOP_RATE * DT_CTRL
      return np.clip(self.soft_stop_accel, output_accel - step, output_accel + step)
    if output_accel > (self.CP.stopAccel if standstill else close_follow.STILL_ROLLING_ACCEL):
      output_accel -= self.CP.stoppingDecelRate * DT_CTRL
    return output_accel

  def update(self, active, CS, a_target, should_stop, accel_limits, freeze_integrator=False):
    """Update longitudinal control. This updates the state machine and runs a PID loop"""
    self.pid.neg_limit = accel_limits[0]
    self.pid.pos_limit = accel_limits[1]

    self.long_control_state = long_control_state_trans(self.CP, active, self.long_control_state, CS.vEgo,
                                                       should_stop, CS.brakePressed,
                                                       CS.cruiseState.standstill)
    if self.long_control_state == LongCtrlState.off:
      self.reset()
      output_accel = 0.

    elif self.long_control_state == LongCtrlState.stopping:
      output_accel = self.last_output_accel
      if self.close_follow:
        output_accel = self._soft_stop(CS.standstill)
      elif output_accel > self.CP.stopAccel:
        output_accel = min(output_accel, 0.0)
        output_accel -= self.CP.stoppingDecelRate * DT_CTRL
      self.reset()

    elif self.long_control_state == LongCtrlState.starting:
      output_accel = self.CP.startAccel
      self.reset()

    else:  # LongCtrlState.pid
      if freeze_integrator:
        self.requests.clear()
      self.requests.append(a_target)
      answered = len(self.requests) == self.requests.maxlen
      error = self.requests[0] - CS.aEgo
      if self.close_follow:
        self.pid.i = min(self.pid.i, float(np.interp(a_target, close_follow.BRAKING_ACCEL_BP, close_follow.BRAKING_INTEGRAL_V)))
      output_accel = self.pid.update(error, speed=CS.vEgo,
                                     feedforward=a_target,
                                     freeze_integrator=freeze_integrator or not answered)

    self.stopping_s = self.stopping_s + DT_CTRL if self.long_control_state == LongCtrlState.stopping else 0.0
    self.last_output_accel = np.clip(output_accel, accel_limits[0], accel_limits[1])
    return self.last_output_accel
