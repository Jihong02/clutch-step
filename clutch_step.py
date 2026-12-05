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


# Pillow로 그린 RGB 프레임을 ST7789 LCD에 전송한다.
class TFT:
    def __init__(self, lcd):
        from PIL import Image, ImageChops, ImageDraw, ImageFont
        self.Image, self.Chops, self.Draw = Image, ImageChops, ImageDraw.Draw
        self.lcd = lcd
        self.previous = None
        self.was_menu = None
        self.fonts = {}
        for size in (10, 12, 14, 23, 29):
            try:
                face = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", size)
            except OSError:
                face = ImageFont.load_default(size=size)
            self.fonts[size] = face
        # 움직이지 않는 코트와 골대를 미리 그려 매 프레임 배경으로 복사한다.
        self.court = Image.new("RGB", (SIZE, SIZE), "#102824")
        draw = self.Draw(self.court)
        draw.rectangle((0, HUD, 239, FLOOR), fill="#193e37")
        for y in range(46, 193, 21):
            draw.line((0, y, 239, y), fill="#25473e")
        draw.rectangle((0, FLOOR, 239, FOOTER - 1), fill="#9f6545")
        draw.line((0, FLOOR, 239, FLOOR), fill="#edab70", width=2)
        draw.line((173, FLOOR + 6, 218, FLOOR + 6), fill="#e8ab78", width=2)
        draw.line((226, 120, 226, FLOOR), fill="#426d66", width=3)
        for x in (RIM_LEFT + 1, 202, RIM_RIGHT - 4):
            draw.line((x, RIM_Y + 2, 201 + (x - 193) // 3, RIM_Y + 15), fill="#97b6a6")
        draw.line((199, RIM_Y + 15, 208, RIM_Y + 15), fill="#97b6a6")
        draw.rectangle(BOARD, fill="#f2e9c8")
        for rect in RIM:
            draw.rectangle(rect, fill="#ff9163")

    def text(self, draw, xy, text, size=12, color="#e9eed7", anchor="la"):
        draw.text(xy, text, fill=color, font=self.fonts[size], anchor=anchor)

    def card(self, draw, x, y, rect, upper, middle, lower):
        draw.rounded_rectangle(rect, radius=12, fill="#102c27", outline="#6d9d84", width=2)
        width = rect[2] - rect[0] - 14
        size = next(size for size in (29, 23, 14)
                    if draw.textlength(upper, font=self.fonts[size]) <= width)
        self.text(draw, (x, y), upper, size, "#ffd276", "mm")
        self.text(draw, (x, y + 32), middle, 12, anchor="mm")
        self.text(draw, (x, y + 55), lower, 10, "#a4d8b1", "mm")

    def draw_athlete(self, draw, x, foot, facing, pose, hand=None):
        """Draw a side-view player anchored at the same feet as the game physics."""
        defender = facing < 0
        jersey, trim, shorts = ("#bc493a", "#ffc49e", "#703439") if defender else (
            "#237e72", "#b7efe2", "#194944")
        skin, shade = ("#c88459", "#905840") if defender else ("#e5aa7d", "#a96751")
        jumping = pose == "block"
        crouch = 3 if pose in {"guard", "charge"} else 0

        # 발 기준 관절 좌표를 화면 좌표로 옮긴다. 얼굴 방향에 맞춰 좌우를 뒤집는다.
        def points(*joints):
            return [(round(x + facing * px), round(foot + py)) for px, py in joints]

        def limb(color, width, *joints):
            draw.line(points(*joints), fill=color, width=width, joint="curve")

        def patch(color, *corners):
            draw.polygon(points(*corners), fill=color)

        # 그림자는 바닥에 두고 신체만 이동시켜 점프 높이를 표현한다.
        draw.ellipse((x - 9, FLOOR - 2, x + 9, FLOOR + 2), fill="#80543e")
        # 뒤쪽 다리를 먼저 그리고 앞쪽 다리와 유니폼을 위에 그린다.
        near_foot = (3, -2)
        far_foot = (-3, -3) if jumping else (-6, -2)
        limb(shade, 4, (-3, -15 + crouch), (-5, -8), far_foot)
        limb("#c7c9bc", 3, far_foot, (far_foot[0] + 2, far_foot[1]))
        limb(skin, 4, (2, -15 + crouch), (5, -8), near_foot)
        limb("#f1eee0", 3, near_foot, (6, -2))
        patch(shorts, (-5, -20 + crouch), (4, -20 + crouch),
              (5, -12 + crouch), (-5, -12 + crouch))
        limb(trim, 1, (4, -18 + crouch), (4, -13 + crouch))

        limb(shade, 4, (0, -33), (0, -28))
        limb(shade, 3, (-3, -29 + crouch), (-6, -23), (-3, -19))
        patch(jersey, (-4, -31 + crouch), (4, -30 + crouch),
              (4, -20 + crouch), (-5, -19 + crouch))
        limb(trim, 1, (-4, -30 + crouch), (-4, -22 + crouch))
        limb(trim, 1, (0, -27 + crouch), (2, -27 + crouch), (0, -23 + crouch))
        draw.ellipse((x - 4, foot - 43, x + 4, foot - 34), fill=skin)
        patch("#2f2425", (-4, -41), (-2, -44), (2, -44),
              (4, -42), (2, -40), (-4, -39))
        patch(skin, (3, -40), (5, -38), (3, -37))
        draw.point(points((2, -39))[0], fill="#2f2425")

        # 공을 잡을 때는 공 가까이에 손을 배치한다. 그 외에는 자세에 맞는 위치를 사용한다.
        if hand is not None:
            wrist = (facing * (hand[0] - x), hand[1] - foot)
        elif jumping:
            wrist = (5, -57)
        else:
            wrist = (7, -28)
        elbow = (5, -40) if jumping or pose in {"fake", "release"} else (7, -24 + crouch)
        limb(skin, 3, (2, -29 + crouch), elbow, wrist)
        wx, wy = points(wrist)[0]
        draw.ellipse((wx - 1, wy - 2, wx + 1, wy + 1), fill=skin)

    def draw_game(self, game, frame):
        draw = self.Draw(frame)
        draw.line((game.left, FLOOR + 11, game.right, FLOOR + 11), width=3, fill="#ffd276")
        for edge in (game.left, game.right):
            draw.line((edge, FLOOR + 7, edge, FLOOR + 13), fill="#ffd276")

        # 수비 충돌 영역에서 발 높이를 가져와 화면과 물리의 점프 높이를 맞춘다.
        defender = game.defender
        self.draw_athlete(draw, defender.x, defender.boxes()[0][3], -1,
                          "block" if defender.state == "jump" else "guard")
        x = game.x
        if game.ball:
            bx, by = game.ball.x, game.ball.y
            self.draw_athlete(draw, x, FLOOR, 1, "release", (x + 9, FLOOR - 47))
        else:
            bx, by = game.hand
            pose = "fake" if game.fake_left else "charge" if game.phase == Phase.CHARGE else "aim"
            self.draw_athlete(draw, x, FLOOR, 1, pose, (bx - 2, by + 2))
            angle = math.radians(game.angle)
            tx, ty = bx + 18 * math.cos(angle), by - 18 * math.sin(angle)
            draw.line((bx, by, tx, ty), fill="#f1e7a3", width=2)
            draw.line((tx - 5, ty, tx, ty, tx, ty + 5), fill="#f1e7a3", width=2)
        draw.ellipse((bx - RADIUS, by - RADIUS, bx + RADIUS, by + RADIUS),
                     fill="#ffae58", outline="#8d4a31")
        draw.line((bx - 2, by + 2, bx + 2, by - 2), fill="#713c25")

        draw.rectangle((0, 0, 239, HUD - 1), fill="#0e211e")
        self.text(draw, (7, 5), f"PTS {game.score:02}", 14, "#ffd276")
        self.text(draw, (119, 5), f"SHOT {game.index + 1:02}/{len(game.spots):02}",
                  12, anchor="ma")
        self.text(draw, (233, 5), f"{game.time_left:3.1f}s", 14,
                  "#ff987d" if game.time_left < 2 else "#e9eed7", "ra")
        draw.rectangle((0, FOOTER, 239, 239), fill="#0e211e")
        self.text(draw, (7, 220), f"{game.angle:.0f} DEG", 12)
        draw.rounded_rectangle((64, 222, 169, 233), radius=4, fill="#34534a")
        power = game.power if game.phase in {Phase.CHARGE, Phase.FLIGHT, Phase.RESULT} else 0
        if power:
            draw.rectangle((67, 225, 67 + round(98 * power), 230), fill="#ffd276")
        if game.phase == Phase.CHARGE:
            self.text(draw, (233, 220), "RELEASE A", 10, "#ffd276", "ra")
        elif game.fake_enabled:
            self.text(draw, (233, 220), "FAKE USED" if game.fake_used else "B: FAKE",
                      10, "#ff9e83" if game.fake_used else "#a4d8b1", "ra")
        if game.phase == Phase.RESULT:
            label = "+2 POINTS" if game.result == "BUCKET" else "0 POINTS"
            self.card(draw, 120, 73, (6, 46, 233, 147), game.result, label,
                      "A: FINAL SCORE" if game.index + 1 == len(game.spots) else "A: NEXT SHOT")

    def render(self, game):
        frame = self.court.copy()
        draw = self.Draw(frame)
        menu = game.phase in {Phase.TITLE, Phase.FINAL}
        if game.phase == Phase.TITLE:
            self.card(draw, 120, 85, (5, 55, 234, 169), "CLUTCH STEP",
                      "Aim  /  Hold A  /  Release",
                      "B: FAKE     A: START" if game.fake_enabled else "A: START")
        elif game.phase == Phase.FINAL:
            self.card(draw, 120, 85, (7, 55, 232, 169), f"{game.score} / 20",
                      f"MADE {game.score // 2} OF 10", "A: TITLE")
        else:
            self.draw_game(game, frame)
        # 처음이나 메뉴 전환 때는 전체 화면을 보내고, 평소에는 이전 프레임과 달라진 부분만 전송한다.
        if self.previous is None or self.was_menu != menu:
            self.lcd.image(frame, rotation=180)
        else:
            for top, bottom in ((0, HUD), (HUD, FOOTER), (FOOTER, SIZE)):
                area = (0, top, SIZE, bottom)
                dirty = self.Chops.difference(self.previous.crop(area), frame.crop(area)).getbbox()
                if dirty:
                    x0, y0, x1, y1 = dirty
                    # 구간 내부 좌표를 전체 이미지 좌표로 바꾼다. 아래 호출에서 LCD의 180도 회전에 맞춰 전송 위치도 바꾼다.
                    patch = frame.crop((x0, top + y0, x1, top + y1))
                    self.lcd.image(patch, rotation=180, x=SIZE - x1, y=SIZE - top - y1)
        self.previous, self.was_menu = frame, menu


# GPIO 상태를 읽어 버튼의 유지, 눌림, 뗌을 구분한다.
class Controls:
    def __init__(self, pins):
        self.pins = pins
        self.stable = set()
        self.pending = {}

    def poll(self, now):
        pressed, released = set(), set()
        for name, pin in self.pins.items():
            # 입력 값이 LOW일 때 눌린 것으로 처리한다.
            down = not pin.value
            if down == (name in self.stable):
                self.pending.pop(name, None)
            # 신호가 24ms 동안 같은 상태를 유지해야 입력을 확정해 접점 떨림을 줄인다.
            elif now - self.pending.setdefault(name, now) >= 0.024:
                self.pending.pop(name)
                if down:
                    self.stable.add(name)
                    pressed.add(name)
                else:
                    self.stable.remove(name)
                    released.add(name)
        return self.stable, pressed, released


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--week", type=int, choices=(2, 3), default=3,
                        help="2: basic defense, 3: add the B-button pump fake (default)")
    args = parser.parse_args()

    # 실행할 때만 장치 모듈을 불러와 라즈베리파이 없는 환경에서도 게임 로직을 테스트할 수 있게 한다.
    import board
    import digitalio
    from adafruit_rgb_display.st7789 import ST7789

    # 종료와 예외 발생 때 백라이트를 끄고 SPI 및 GPIO 자원을 정리한다.
    with ExitStack() as stack:
        spi = stack.enter_context(board.SPI())
        dc = stack.enter_context(digitalio.DigitalInOut(board.D25))
        backlight = stack.enter_context(digitalio.DigitalInOut(board.D26))
        backlight.switch_to_output(value=True)
        stack.callback(setattr, backlight, "value", False)
        # SPI 24MHz로 240×240 패널을 구동한다. y_offset은 화면을 쓰기 시작할 컨트롤러 메모리의 행이다.
        lcd = ST7789(spi, cs=None, dc=dc, rst=None, baudrate=24_000_000,
                     width=SIZE, height=SIZE, y_offset=80)
        pins = {}
        game = Game(fake_enabled=args.week == 3)
        for name, number in PINS.items():
            if name == "b" and not game.fake_enabled:
                continue
            pin = stack.enter_context(digitalio.DigitalInOut(getattr(board, f"D{number}")))
            pin.switch_to_input()
            pins[name] = pin
        display, controls = TFT(lcd), Controls(pins)
        display.render(game)
        print("Clutch Step ready", flush=True)
        # 시스템 시각 변경의 영향을 받지 않는 단조 시계로 경과 시간을 측정한다.
        last = last_draw = time.monotonic()
        while True:
            now = time.monotonic()
            game.update(now - last, *controls.poll(now))
            last = now
            # 입력과 물리 갱신을 화면 전송과 분리하고 LCD 전송을 최대 초당 24회로 제한한다.
            if now - last_draw >= 1 / 24:
                display.render(game)
                last_draw = now
            time.sleep(0.006)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
