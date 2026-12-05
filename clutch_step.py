"""Clutch Step weeks 2 and 3 for the Raspberry Pi TFT Bonnet."""

import argparse
import math
import random
import time
from contextlib import ExitStack
from dataclasses import dataclass
from enum import Enum, auto

# LCD 좌표는 왼쪽 위가 원점이다. x는 오른쪽, y는 아래로 증가한다.
SIZE = 240
HUD, FLOOR, FOOTER = 24, 199, 216
RIM_Y, RIM_LEFT, RIM_RIGHT = 112, 191, 217
RADIUS = 4
# 게임 물리 단위는 픽셀과 초다. 아래로 가속하므로 중력은 양수다.
GRAVITY = 280
MIN_SPEED, MAX_SPEED = 148, 255
TIME_LIMIT = 8.0
GAUGE_UP = 0.78
FAKE_DURATION = 0.17
HOLD_DISTANCE = 31
# 입력 핀 번호는 물리 헤더 위치가 아닌 BCM GPIO 번호다.
PINS = {"up": 17, "down": 22, "left": 27, "right": 23, "a": 5, "b": 6}
# 각 항목은 (시작 x좌표, 이동 구역 왼쪽 끝, 오른쪽 끝)이다.
SPOTS = ((41, 27, 60), (57, 43, 76), (73, 59, 92), (89, 75, 108), (105, 91, 124))
RIM = ((RIM_LEFT - 2, RIM_Y - 1, RIM_LEFT + 1, RIM_Y + 2),
       (RIM_RIGHT - 1, RIM_Y - 1, RIM_RIGHT + 2, RIM_Y + 2))
BOARD = (220, 83, 223, 121)


# 상태별로 입력을 제한한다. 시작 → 준비 → 충전 → 비행 → 슛 결과 → 최종 점수 순으로 진행한다.
class Phase(Enum):
    TITLE = auto()
    READY = auto()
    CHARGE = auto()
    FLIGHT = auto()
    RESULT = auto()
    FINAL = auto()


@dataclass
# 공의 중심 좌표와 두 축의 속도를 저장한다.
class Ball:
    x: float
    y: float
    vx: float
    vy: float


def segment_box(x, y, dx, dy, rect):
    """Return where a swept point first enters a rectangle, in [0, 1]."""
    left, top, right, bottom = rect
    # 이동 시작은 0, 끝은 1이다. 두 축에서 사각형 안에 들어 있는 시간 구간을 겹쳐 첫 접촉을 찾는다.
    first, last = 0.0, 1.0
    for origin, delta, low, high in ((x, dx, left, right), (y, dy, top, bottom)):
        # 이 축에서 이동하지 않으면 처음부터 구간 안인지 확인한다.
        if not delta:
            if not low <= origin <= high:
                return None
            continue
        enter, leave = (low - origin) / delta, (high - origin) / delta
        if enter > leave:
            enter, leave = leave, enter
        first, last = max(first, enter), min(last, leave)
        if first > last:
            return None
    return first


def sweep_ball(x, y, dx, dy, rect):
    """Sweep a circle against a rectangle, including the rounded corners."""
    left, top, right, bottom = rect
    # 공 반지름만큼 넓힌 사각형의 변부터 검사한다. 모서리는 원으로 따로 검사해 접촉을 구한다.
    candidates = [segment_box(x, y, dx, dy, (left - RADIUS, top, right + RADIUS, bottom)),
                  segment_box(x, y, dx, dy, (left, top - RADIUS, right, bottom + RADIUS))]
    length = dx * dx + dy * dy
    for cx, cy in ((left, top), (left, bottom), (right, top), (right, bottom)):
        ox, oy = x - cx, y - cy
        offset = ox * ox + oy * oy - RADIUS * RADIUS
        if offset <= 0:
            candidates.append(0.0)
        elif length:
            projection = ox * dx + oy * dy
            # 공의 이동 경로와 모서리 원이 만나는지 판별식을 계산한다.
            discriminant = projection * projection - length * offset
            if discriminant >= 0:
                contact = (-projection - math.sqrt(discriminant)) / length
                if 0 <= contact <= 1:
                    candidates.append(contact)
    return min((hit for hit in candidates if hit is not None), default=None)


