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
# 수비의 접근, 반응 대기, 블록 점프, 착지 후 회복 상태를 관리한다.
class Defender:
    x: float
    state: str = "approach"
    remaining: float = 0.0

    REACTION = 0.13
    JUMP_TIME = 0.64
    RECOVERY = 0.68
    JUMP_HEIGHT = 30
    SPEED = 31

    # 발사나 페이크가 들어와도 접근 상태일 때만 점프 예약을 시작한다.
    def react(self):
        if self.state == "approach":
            self.state, self.remaining = "reaction", self.REACTION

    def update(self, dt, player_x):
        # 한 프레임에 상태가 바뀌면 남은 시간을 다음 상태에 이어서 적용한다.
        while self.state != "approach" and dt >= self.remaining:
            dt -= self.remaining
            self.state, self.remaining = {
                "reaction": ("jump", self.JUMP_TIME),
                "jump": ("recover", self.RECOVERY),
                "recover": ("approach", 0),
            }[self.state]
        if self.state == "approach":
            # 선수 앞 목표 간격으로 접근한다. 이동량을 제한해 목표 지점을 지나치지 않게 한다.
            gap = player_x + HOLD_DISTANCE - self.x
            self.x += math.copysign(min(abs(gap), self.SPEED * dt), gap)
        else:
            self.remaining -= dt

    # 몸과 머리는 항상 판정에 포함하고, 블록 팔은 점프 중에만 추가한다.
    def boxes(self):
        lift = 0
        if self.state == "jump":
            # 점프 진행도를 0~1로 환산하고, 포물선으로 발 높이를 계산한다.
            portion = self.remaining / self.JUMP_TIME
            lift = 4 * self.JUMP_HEIGHT * portion * (1 - portion)
        foot = FLOOR - lift
        boxes = [(self.x - 7, foot - 34, self.x + 7, foot),
                 (self.x - 5, foot - 44, self.x + 5, foot - 32)]
        if self.state == "jump":
            boxes.append((self.x - 8, foot - 58, self.x - 3, foot - 30))
        return boxes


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


# 게임 규칙만 관리한다. 하드웨어 없이 입력과 시간을 넘겨 테스트할 수 있다.
class Game:
    def __init__(self, rng=None, *, fake_enabled=True):
        self.rng = rng or random.Random()
        self.fake_enabled = fake_enabled
        self.phase = Phase.TITLE
        self.score = 0
        self.index = 0
        self.result = ""

    def begin_game(self):
        # 다섯 위치를 각각 두 번 사용한다. 두 묶음의 경계에서도 같은 위치가 연속되지 않게 한다.
        first, second = list(SPOTS), list(SPOTS)
        self.rng.shuffle(first)
        self.rng.shuffle(second)
        if first[-1] == second[0]:
            second[0], second[1] = second[1], second[0]
        self.spots = first + second
        self.score = self.index = 0
        self.begin_attempt()

    # 위치, 각도, 타이머, 공, 수비와 페이크 사용 여부를 새 슛에 맞게 초기화한다.
    def begin_attempt(self):
        self.x, self.left, self.right = self.spots[self.index]
        self.defender = Defender(self.x + 43)
        self.angle = 57.0
        self.time_left = TIME_LIMIT
        self.charge = 0.0
        self.fake_left = 0.0
        self.fake_used = False
        self.ball = None
        self.result = ""
        self.phase = Phase.READY

    @property
    def power(self):
        # 버튼을 누른 시간을 삼각파로 변환해 힘이 0 → 1 → 0으로 반복되게 한다.
        return 1 - abs((self.charge / GAUGE_UP) % 2 - 1)

    @property
    def hand(self):
        # 페이크 중에 손이 올라갔다 내려오도록 한다. 동작 시작과 끝에서는 손이 원래 높이에 있다.
        lift = 8 * math.sin(math.pi * self.fake_left / FAKE_DURATION)
        return self.x + 11, FLOOR - 43 - lift

    def shoot(self):
        angle = math.radians(self.angle)
        # 게이지 값으로 발사 속도를 정한다. 위쪽으로 발사하므로 초기 y속도는 음수다.
        speed = MIN_SPEED + self.power * (MAX_SPEED - MIN_SPEED)
        self.ball = Ball(*self.hand, speed * math.cos(angle), -speed * math.sin(angle))
        self.defender.react()
        self.phase = Phase.FLIGHT

    # 결과를 확정하고 상태를 전환해 같은 공이 두 번 득점하지 않게 한다.
    def finish(self, result):
        self.result = result
        if result == "BUCKET":
            self.score += 2
        self.phase = Phase.RESULT

    def update(self, dt, held=frozenset(), pressed=frozenset(), released=frozenset()):
        # held는 누르고 있는 입력, pressed와 released는 이번 갱신에서 새로 감지한 눌림과 뗌이다.
        if self.phase == Phase.TITLE:
            if "a" in pressed:
                self.begin_game()
        elif self.phase == Phase.FINAL:
            if "a" in pressed:
                self.phase = Phase.TITLE
        elif self.phase == Phase.RESULT:
            if "a" in pressed:
                self.index += 1
                if self.index == len(self.spots):
                    self.phase = Phase.FINAL
                else:
                    self.begin_attempt()
        elif self.phase == Phase.FLIGHT:
            # 비행 시간을 잘게 나눠 공의 곡선 경로와 움직이는 수비를 함께 계산한다.
            while dt > 0 and self.phase == Phase.FLIGHT:
                step = min(1 / 240, dt)
                self.defender.update(step, self.x)
                self.flight(step)
                dt -= step
        else:
            # 타이머는 준비나 충전 중에 줄어든다. 이미 날아가는 공은 끝까지 판정한다.
            self.time_left = max(0, self.time_left - dt)
            if not self.time_left:
                self.finish("TIME UP")
                return
            self.defender.update(dt, self.x)
            self.fake_left = max(0, self.fake_left - dt)
            # 충전 중에는 위치와 각도를 고정한다. A를 놓을 때 현재 게이지로 발사한다.
            if self.phase == Phase.CHARGE:
                self.charge += dt
                if "a" in released:
                    self.shoot()
                return
            # 페이크 모션이 끝날 때까지 이동이나 새 슛 입력을 받지 않는다.
            if self.fake_left:
                return
            if "a" in pressed:
                self.charge = 0
                self.phase = Phase.CHARGE
            elif self.fake_enabled and "b" in pressed and not self.fake_used:
                self.fake_used = True
                self.fake_left = FAKE_DURATION
                self.defender.react()
            else:
                directions = held.intersection({"left", "right", "up", "down"})
                if len(directions) == 1:
                    action = next(iter(directions))
                    if action in {"left", "right"}:
                        move = (1 if action == "right" else -1) * 43 * dt
                        # 시작 위치별 이동 구역을 적용하고 수비와 겹치지 않도록 오른쪽 한계를 정한다.
                        limit = min(self.right, self.defender.x - 19)
                        self.x = max(self.left, min(limit, self.x + move))
                    else:
                        change = (1 if action == "up" else -1) * 43 * dt
                        self.angle = max(40, min(75, self.angle + change))

    def flight(self, dt):
        ball = self.ball
        dx = ball.vx * dt
        # 한 구간에서의 평균 y속도에 경과 시간을 곱해 공의 이동량을 구한다.
        dy = (ball.vy + GRAVITY * dt / 2) * dt
        # 충돌과 득점이 같은 구간에서 일어날 수 있으므로, 사건을 모아 가장 먼저 발생한 것만 적용한다.
        events = []
        for result, boxes in (("BLOCKED", self.defender.boxes()), ("RIM OUT", RIM),
                              ("BACKBOARD", (BOARD,))):
            for rect in boxes:
                t = sweep_ball(ball.x, ball.y, dx, dy, rect)
                if t is not None:
                    events.append((t, result))
        # 공 중심이 아래로 림 높이를 지날 때만 득점을 검사한다. 림 양쪽에 공 반지름만큼 여유를 둔다.
        if dy > 0 and ball.y < RIM_Y <= ball.y + dy:
            t = (RIM_Y - ball.y) / dy
            rim_x = ball.x + t * dx
            if RIM_LEFT + 2 + RADIUS <= rim_x <= RIM_RIGHT - 2 - RADIUS:
                events.append((t, "BUCKET"))
        if dy > 0 and ball.y + dy >= FLOOR - RADIUS:
            t = max(0, (FLOOR - RADIUS - ball.y) / dy)
            events.append((t, "SHORT" if ball.x + t * dx < RIM_LEFT else "LONG"))
        if dx > 0 and ball.x + dx >= SIZE + RADIUS:
            events.append(((SIZE + RADIUS - ball.x) / dx, "OUT OF BOUNDS"))
        if dy < 0 and ball.y + dy <= HUD - RADIUS:
            events.append(((HUD - RADIUS - ball.y) / dy, "OUT OF BOUNDS"))
        if events:
            t, result = min(events, key=lambda event: event[0])
            ball.x += dx * t
            ball.y += dy * t
            self.finish(result)
        else:
            ball.x += dx
            ball.y += dy
            ball.vy += GRAVITY * dt


