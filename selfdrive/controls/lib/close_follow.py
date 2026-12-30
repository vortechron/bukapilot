"""Follow feel for the Proton X50 FL and S70, which see the car ahead with the camera only.

Every other car keeps the stock gaps, costs and lead handling.
"""
import math
from dataclasses import dataclass

import numpy as np

from cereal import log
from openpilot.common.realtime import DT_MDL

# A small cost on acceleration itself, not the stock's large cost on changing it.
# The stock costs answer the lead late, so the gap swings and the brake comes in hard.
GAP_COST = 1.6
ACCEL_COST = 1.0
JERK_COST = 0.5

# When the lead pulls away, that gap cost alone takes about 15 s to close up again.
# It rises while the car could close in faster and still lose that speed without braking.
CATCH_UP_GAP_COST = 6.0
CATCH_UP_SPARE_SPEED = 2.0  # m/s, where the full cost applies
CATCH_UP_DECEL = 0.2  # m/s^2
CATCH_UP_MARGIN = 1.0  # m, more than the camera's distance noise

# Share of the safe distance where the danger cost starts. In town the stock share lets the
# gap soak up a short slowdown. On the highway that leaves too little room for a hard stop.
DANGER_SPEED_BP = [12.0, 25.0]
DANGER_FACTOR_V = [0.75, 0.85]
# Ten times the stock cost in town, or a car that squeezes in close and then stops gets hit.
# On the highway that would slam the brake for every slower car that cuts in.
DANGER_COST_BP = [6.0, 14.0, 25.0]  # m/s
DANGER_COST_V = [1000.0, 100.0, 30.0]

# The car answers a request late, so braking that the plan wants before then never happens.
# When that leaves the car more than LATE_SPEED too fast, the next requests make up for it.
LATE_SPEED = 0.3  # m/s
LATE_S = 0.3

# The camera's small lead accelerations are mostly noise. Hard braking is real.
LEAD_BRAKE_BP = [0.5, 1.5]
MILD_LEAD_ACCEL_TRUST = 0.7
LEAD_FILTER_S = 0.25

# Without this the car drives at a stopped lead when the camera blinks.
LEAD_MEMORY_SPEED_BP = [1.0, 5.0]
LEAD_MEMORY_S = [3.0, 1.5]
ONE_LOST_MEMORY_S = 0.3  # while the camera still shows another car

# A distance that jumps by more than this is another car.
NEW_LEAD_JUMP_BP = [10.0, 100.0]  # m
NEW_LEAD_JUMP_V = [3.0, 12.0]  # m

# The last moment of a stop. The brake eases off to this, then presses harder if the car still rolls.
SOFT_STOP_ACCEL = -0.35  # m/s^2
SOFT_STOP_RATE = 2.0  # m/s^3
SOFT_STOP_S = 0.7
STILL_ROLLING_ACCEL = -2.0  # m/s^2
SOFT_STOP_SPEED = 0.5  # m/s, until then the plan does the stopping

# The extra gas learned on a climb may stay this large while braking, or the brake is too weak after the top.
BRAKING_ACCEL_BP = [-1.0, -0.3]  # m/s^2
BRAKING_INTEGRAL_V = [0.0, 2.0]  # m/s^2


@dataclass(frozen=True)
class FollowGap:
  t_follow: float  # s
  stop_distance: float  # m, the car comes to rest about 2 m closer

  def at(self, v_ego: float) -> float:
    return self.t_follow * v_ego + self.stop_distance


def get_follow_gap(personality) -> FollowGap:
  if personality == log.LongitudinalPersonality.aggressive:
    return FollowGap(0.8, 5.5)
  elif personality == log.LongitudinalPersonality.standard:
    return FollowGap(0.95, 6.2)
  elif personality == log.LongitudinalPersonality.relaxed:
    return FollowGap(1.18, 7.2)
  raise NotImplementedError("Longitudinal personality not supported")


def is_following(lead, v_ego: float, personality) -> bool:
  return lead.status and lead.dRel < 2.0 * get_follow_gap(personality).at(v_ego)


def get_gap_cost(leads, v_ego: float, gap: FollowGap) -> float:
  cost = CATCH_UP_GAP_COST
  for lead in leads:
    if lead.status:
      extra = lead.dRel - gap.at(v_ego) - CATCH_UP_MARGIN
      spare_speed = math.sqrt(2.0 * CATCH_UP_DECEL * extra) - (v_ego - lead.vLead) if extra > 0.0 else 0.0
      cost = min(cost, float(np.interp(spare_speed, [0.0, CATCH_UP_SPARE_SPEED], [GAP_COST, CATCH_UP_GAP_COST])))
  return cost


@dataclass
class SteadyLead:
  """One camera lead with the noise taken out. Same fields the solver reads from radarState."""
  status: bool = False
  dRel: float = 0.0
  vLead: float = 0.0
  aLeadK: float = 0.0
  aLeadTau: float = 0.0


class LeadFilter:
  """Smooths one camera lead and remembers it for a moment when the camera loses it."""

  def __init__(self):
    self.unseen_s = math.inf
    self.d = self.v = self.a = self.tau = self.braking = 0.0

  def update(self, lead, v_ego: float, all_lost: bool) -> SteadyLead:
    self.d = max(self.d + (self.v - v_ego) * DT_MDL, 0.0)
    # One NaN from the model would otherwise stay in the filter.
    seen = lead.status and math.isfinite(lead.dRel + lead.vLead + lead.aLeadK)
    jumped = seen and abs(lead.dRel - self.d) > np.interp(lead.dRel, NEW_LEAD_JUMP_BP, NEW_LEAD_JUMP_V)
    # The camera can flip between two cars. The one that needs less braking has to wait.
    waits = jumped and lead.dRel + lead.vLead**2 / 5.0 > self.d + self.v**2 / 5.0
    memory_s = np.interp(v_ego, LEAD_MEMORY_SPEED_BP, LEAD_MEMORY_S) if all_lost else ONE_LOST_MEMORY_S
    if (waits or not seen) and self.unseen_s < memory_s:
      self._remember()
    elif seen:
      if jumped or math.isinf(self.unseen_s):
        self.v, self.a = lead.vLead, 0.0
      self._correct(lead)
    else:
      self.unseen_s = math.inf
      return SteadyLead()
    trust = float(np.interp(self.braking, [0.0, 1.0], [MILD_LEAD_ACCEL_TRUST, 1.0]))
    return SteadyLead(True, self.d, self.v, self.a * trust, self.tau)

  def _remember(self):
    self.unseen_s += DT_MDL
    self.v = max(self.v + self.a * DT_MDL, 0.0)
    self.a *= LEAD_FILTER_S / (LEAD_FILTER_S + DT_MDL)

  def _correct(self, lead):
    braking = float(np.interp(-lead.aLeadK, LEAD_BRAKE_BP, [0.0, 1.0]))
    # Hard braking skips the filter, but not for a single bad frame.
    alpha = DT_MDL / (LEAD_FILTER_S * (1.0 - min(braking, self.braking)) + DT_MDL)
    self.v += alpha * (lead.vLead - self.v)
    self.a += alpha * (lead.aLeadK - self.a)
    self.d, self.tau, self.braking = lead.dRel, lead.aLeadTau, braking
    self.unseen_s = 0.0
