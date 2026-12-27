"""Five non-overlapping control rows, including the entire visible +/- area."""
import pygame

import config
import lcars_theme as t

ROW_H = 32
BTN_W, BTN_H = 39, 27
ROW_LABELS = ("SLEEP TIME", "WAKE TIME", "BRIGHTNESS", "CYCLE TIME", "TIME FORMAT")
_COLORS = (t.PERIWINKLE, t.PEACH, t.LAVENDER, t.BLUE, t.SALMON)


def minus_button_rect(content_rect, i):
    return pygame.Rect(content_rect.x, content_rect.y + i*ROW_H, BTN_W, BTN_H)


def plus_button_rect(content_rect, i):
    return pygame.Rect(content_rect.right - BTN_W, content_rect.y + i*ROW_H, BTN_W, BTN_H)


def back_button_rect(content_rect):
    return pygame.Rect(content_rect.x, content_rect.y + ROW_H * len(ROW_LABELS), 172, BTN_H)


def hit_test(content_rect, pos):
    if back_button_rect(content_rect).collidepoint(pos):
        return "back"
    # Each drawn button has 5 px of vertical separation. Give two of
    # those to each neighbor. The middle pixel deliberately stays inert.
    for i in range(len(ROW_LABELS)):
        for button, delta in ((minus_button_rect, -1), (plus_button_rect, 1)):
            if button(content_rect, i).inflate(8, 4).collidepoint(pos):
                return i, delta
    return None


def fmt_clock(total_min, twelve_hour=True):
    hh, mm = divmod(int(total_min) % 1440, 60)
    if twelve_hour:
        return f"{hh % 12 or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}"
    return f"{hh:02d}:{mm:02d}"


def draw(surface, content_rect, user_settings):
    twelve = user_settings["time_format_12h"]
    values = [fmt_clock(user_settings["quiet_hours_start_min"], twelve),
              fmt_clock(user_settings["quiet_hours_end_min"], twelve),
              f"{round(user_settings['brightness_default'] * 100)}%",
              f"{user_settings['carousel_interval_sec']} SEC",
              "12-HOUR" if twelve else "24-HOUR"]
    for i, (name, val, col) in enumerate(zip(ROW_LABELS, values, _COLORS)):
        m, p = minus_button_rect(content_rect, i), plus_button_rect(content_rect, i)
        y = m.y
        t.cap(surface, *m, col)
        t.cap(surface, *p, col, "right")
        for x in (m.x+12, p.x+10):
            pygame.draw.rect(surface, t.BLACK, (x, y+12, 16, 3))
        pygame.draw.rect(surface, t.BLACK, (p.x+17, y+6, 3, 16))
        t.label(surface, 117, y+19, name, 15, col, max_w=74, cache=True)
        t.label(surface, 269, y+20, val, 18, t.BRIGHT, "right", 75)
        if i < 4:
            pygame.draw.rect(surface, t.LEG, (116, y+29, 154, 1))
    back = back_button_rect(content_rect)
    t.cap(surface, *back, t.PEACH)
    pygame.draw.polygon(surface, t.BLACK, [(81, 204), (89, 198), (89, 202), (98, 202),
                                         (98, 206), (89, 206), (89, 211)])
    t.label(surface, 229, 211, "BACK TO SHIP'S LOG", 18, t.BLACK, "right", 126, cache=True)
    t.cap(surface, 245, 191, 71, 27, t.PERIWINKLE, "right")
    t.label(surface, 279, 211, "V" + str(config.APP_VERSION), 18, t.BLACK, "center", 62, cache=True)
