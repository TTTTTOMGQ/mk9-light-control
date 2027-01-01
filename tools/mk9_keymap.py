#!/usr/bin/env python3
"""Verified 98-key LED mask map for the Lenovo MK9 (17EF:61B6).

The hidden per-key lighting mode is lighting mode 12. Its report 0x0B is
127 bytes: [report id 0x0B, 0x01, mask...]. In the game-mode mask, byte
index = 2 + 6*column + row for the 6 matrix rows (0=function row,
1=number row, 2=Q row, 3=home row, 4=Shift row, 5=bottom row).
Not every matrix position is populated; this table contains exactly the
98 keys that were verified on the physical keyboard.
"""
from __future__ import annotations

GAME_MODE = 12
MASK_REPORT_ID = 0x0B
MASK_LENGTH = 127
MASK_HEADER_BYTE = 0x01
MASK_ON_VALUE = 0x07

# Canonical key names. Slot values are byte indexes in the 0x0B report.
KEY_TO_SLOT: dict[str, int] = {
    # function row
    "Esc": 8, "F1": 14, "F2": 20, "F3": 26, "F4": 32, "F5": 38, "F6": 44,
    "F7": 50, "F8": 56, "F9": 62, "F10": 68, "F11": 74, "F12": 80,
    "Delete": 86, "Insert": 92, "PageUp": 98, "PageDown": 104,
    # number row + numpad top row
    "Grave": 3, "1": 9, "2": 15, "3": 21, "4": 27, "5": 33, "6": 39,
    "7": 45, "8": 51, "9": 57, "0": 63, "Minus": 69, "Equal": 75,
    "Backspace": 81, "NumLock": 93, "NumDivide": 99, "NumMultiply": 105,
    "NumSubtract": 111,
    # Q row + numpad 7-9
    "Tab": 4, "Q": 10, "W": 16, "E": 22, "R": 28, "T": 34, "Y": 40,
    "U": 46, "I": 52, "O": 58, "P": 64, "LBracket": 70, "RBracket": 76,
    "Backslash": 82, "Num7": 94, "Num8": 100, "Num9": 106,
    # home row + numpad 4-6 and +
    "CapsLock": 5, "A": 11, "S": 17, "D": 23, "F": 29, "G": 35, "H": 41,
    "J": 47, "K": 53, "L": 59, "Semicolon": 65, "Quote": 71, "Enter": 83,
    "Num4": 95, "Num5": 101, "Num6": 107, "NumAdd": 113,
    # Shift row + Up + numpad 1-3
    "LShift": 6, "Z": 12, "X": 18, "C": 24, "V": 30, "B": 36, "N": 42,
    "M": 48, "Comma": 54, "Period": 60, "Slash": 66, "RShift": 78,
    "Up": 90, "Num1": 96, "Num2": 102, "Num3": 108,
    # bottom row + arrows + numpad 0 . Enter
    "LCtrl": 7, "Win": 13, "LAlt": 19, "Space": 37, "RAlt": 61, "Fn": 67,
    "RCtrl": 73, "Left": 79, "Down": 91, "Right": 97, "Num0": 103,
    "NumDecimal": 109, "NumEnter": 115,
}

SLOT_TO_KEY: dict[int, str] = {slot: name for name, slot in KEY_TO_SLOT.items()}

# Case-insensitive friendly aliases. Keys are lowercase.
_ALIASES: dict[str, str] = {
    "escape": "Esc", "esc": "Esc",
    "del": "Delete", "ins": "Insert",
    "pgup": "PageUp", "pageup": "PageUp",
    "pgdn": "PageDown", "pagedown": "PageDown",
    "grave": "Grave", "tilde": "Grave", "backtick": "Grave", "~": "Grave", "`": "Grave",
    "minus": "Minus", "-": "Minus",
    "equal": "Equal", "=": "Equal",
    "bksp": "Backspace", "backspace": "Backspace",
    "num": "NumLock", "numlock": "NumLock", "num_lock": "NumLock",
    "numdivide": "NumDivide", "num/": "NumDivide", "numpad/": "NumDivide", "numpaddivide": "NumDivide",
    "nummultiply": "NumMultiply", "num*": "NumMultiply", "numpad*": "NumMultiply",
    "numsubtract": "NumSubtract", "num-": "NumSubtract", "numpad-": "NumSubtract",
    "numadd": "NumAdd", "num+": "NumAdd", "numpad+": "NumAdd",
    "numdecimal": "NumDecimal", "num.": "NumDecimal", "numpad.": "NumDecimal", "numdot": "NumDecimal",
    "numenter": "NumEnter", "num_enter": "NumEnter", "numpadenter": "NumEnter",
    "tab": "Tab", "caps": "CapsLock", "capslock": "CapsLock", "caps_lock": "CapsLock",
    "[": "LBracket", "lbracket": "LBracket", "leftbracket": "LBracket",
    "]": "RBracket", "rbracket": "RBracket", "rightbracket": "RBracket",
    "\\": "Backslash", "backslash": "Backslash",
    ";": "Semicolon", "semicolon": "Semicolon",
    "'": "Quote", "quote": "Quote", "apostrophe": "Quote",
    ",": "Comma", "comma": "Comma",
    ".": "Period", "period": "Period", "dot": "Period",
    "/": "Slash", "slash": "Slash",
    "lshift": "LShift", "leftshift": "LShift", "left_shift": "LShift",
    "rshift": "RShift", "rightshift": "RShift", "right_shift": "RShift",
    "lctrl": "LCtrl", "leftctrl": "LCtrl", "leftcontrol": "LCtrl", "left_control": "LCtrl",
    "rctrl": "RCtrl", "rightctrl": "RCtrl", "rightcontrol": "RCtrl", "right_control": "RCtrl",
    "lalt": "LAlt", "leftalt": "LAlt", "left_alt": "LAlt",
    "ralt": "RAlt", "rightalt": "RAlt", "right_alt": "RAlt",
    "win": "Win", "lwin": "Win", "leftwin": "Win", "left_win": "Win",
    "space": "Space", "spacebar": "Space", "space_bar": "Space", "fn": "Fn",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "uparrow": "Up", "downarrow": "Down", "leftarrow": "Left", "rightarrow": "Right",
    "up_arrow": "Up", "down_arrow": "Down", "left_arrow": "Left", "right_arrow": "Right",
    "numpad0": "Num0", "numpad1": "Num1", "numpad2": "Num2", "numpad3": "Num3", "numpad4": "Num4",
    "numpad5": "Num5", "numpad6": "Num6", "numpad7": "Num7", "numpad8": "Num8", "numpad9": "Num9",
}
_CANON_LOWER: dict[str, str] = {name.lower(): name for name in KEY_TO_SLOT}


class KeyNameError(ValueError):
    pass


def resolve_key(name: str) -> int:
    """Resolve a canonical key name or friendly alias to its 0x0B byte index."""
    if not isinstance(name, str) or not name.strip():
        raise KeyNameError(f"invalid key name: {name!r}")
    text = name.strip()
    if text in KEY_TO_SLOT:
        return KEY_TO_SLOT[text]
    lower = text.lower()
    if lower in _CANON_LOWER:
        return KEY_TO_SLOT[_CANON_LOWER[lower]]
    if lower in _ALIASES:
        return KEY_TO_SLOT[_ALIASES[lower]]
    raise KeyNameError(f"unknown key name {name!r}; see KEY_TO_SLOT in mk9_keymap.py")


def canonical_key(name: str) -> str:
    return SLOT_TO_KEY[resolve_key(name)]


def build_mask(keys: list[str], value: int = MASK_ON_VALUE, header: int = MASK_HEADER_BYTE) -> bytes:
    """Build a 0x0B report lighting only the given keys."""
    if not 0 <= value <= 255 or not 0 <= header <= 255:
        raise ValueError("mask value/header must fit in one byte")
    buf = bytearray(MASK_LENGTH)
    buf[0] = MASK_REPORT_ID
    buf[1] = header
    for name in keys:
        buf[resolve_key(name)] = value
    return bytes(buf)


if __name__ == "__main__":
    print(f"{len(KEY_TO_SLOT)} keys, {len(SLOT_TO_KEY)} unique slots")
    for name, slot in sorted(KEY_TO_SLOT.items(), key=lambda item: item[1]):
        print(f"{slot:3d}  {name}")
