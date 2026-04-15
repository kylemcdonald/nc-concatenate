#!/usr/bin/env python3

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, List, Optional


TOOL_COMMENT_RE = re.compile(r"^\(T(?P<number>\d+)\b")
TOOL_CALL_RE = re.compile(r"^T(?P<number>\d+)\s+M6$")
SPINDLE_RE = re.compile(r"^S(?P<speed>[-+]?\d+(?:\.\d+)?)\s+(?P<direction>M[34])$")
WCS_RE = re.compile(r"^G5[4-9](?:\s+P\d+)?$")
ZMIN_RE = re.compile(r"ZMIN=([-+]?\d+(?:\.\d+)?)")
TOKEN_RE = re.compile(r"[A-Z][-+0-9.]+")


@dataclass
class Section:
    source: Path
    operation_comment: str
    tool_number: int
    tool_comment: str
    setup_lines: List[str]
    body_lines: List[str]


@dataclass
class ParsedProgram:
    source: Path
    prologue_lines: List[str]
    footer_lines: List[str]
    section: Section


@dataclass
class MachineState:
    tool_number: Optional[int] = None
    spindle_speed: Optional[str] = None
    spindle_direction: Optional[str] = None
    spindle_running: bool = False
    plane: Optional[str] = None
    abs_mode: Optional[str] = None
    feed_mode: Optional[str] = None
    wcs: Optional[str] = None
    coolant: Optional[str] = None
    motion_mode: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    z: Optional[float] = None


def natural_sort_key(path: Path) -> List[object]:
    parts = re.split(r"(\d+)", path.name)
    key: List[object] = []
    for part in parts:
        if part.isdigit():
            key.append(int(part))
        else:
            key.append(part.lower())
    return key


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Merge Fusion 360-style standalone .nc toolpaths into one file with manual tool changes."
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        help="Input .nc files. Defaults to all .nc files in the data directory, excluding the output file.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="output.nc",
        help="Output .nc file path. Default: output.nc",
    )
    parser.add_argument(
        "--program-name",
        help="Program name comment written on line 2. Defaults to the output filename stem.",
    )
    return parser.parse_args()


def discover_inputs(raw_inputs: Iterable[str], output_path: Path) -> List[Path]:
    if raw_inputs:
        paths = [Path(item) for item in raw_inputs]
    else:
        data_dir = Path.cwd() / "data"
        paths = [
            path
            for path in data_dir.glob("*.nc")
            if path.resolve() != output_path.resolve()
        ]
    paths = sorted(paths, key=natural_sort_key)
    if not paths:
        raise ValueError("No input .nc files found.")
    return paths


def first_blank_line(lines: List[str]) -> int:
    for index, line in enumerate(lines):
        if line == "":
            return index
    raise ValueError("Missing blank line between the program prologue and the operation section.")


def is_motion_start(line: str) -> bool:
    if not line:
        return False
    if re.search(r"(^| )([XYZABCIJKR][-+]?\d)", line):
        return True
    return bool(re.match(r"^G(?:0|1|2|3|80|81|82|83|84|85|86|87|88|89)\b", line))


def parse_program(path: Path) -> ParsedProgram:
    lines = path.read_text().splitlines()
    if len(lines) < 12:
        raise ValueError(f"{path.name}: file is too short to be a Fusion export.")
    if lines[0] != "%":
        raise ValueError(f"{path.name}: missing starting % line.")
    if lines[-1] != "%":
        raise ValueError(f"{path.name}: missing ending % line.")
    if lines[-2] != "M30":
        raise ValueError(f"{path.name}: expected M30 on the second-to-last line.")

    tool_comment = lines[2]
    tool_comment_match = TOOL_COMMENT_RE.match(tool_comment)
    if not tool_comment_match:
        raise ValueError(f"{path.name}: could not parse tool comment {tool_comment!r}.")

    blank_index = first_blank_line(lines)
    if blank_index < 4:
        raise ValueError(f"{path.name}: unexpected prologue layout.")

    section_start = blank_index + 1
    if section_start + 2 >= len(lines):
        raise ValueError(f"{path.name}: missing section content.")

    operation_comment = lines[section_start]
    tool_call = lines[section_start + 1]
    tool_call_match = TOOL_CALL_RE.match(tool_call)
    if not tool_call_match:
        raise ValueError(f"{path.name}: expected a tool call after the operation comment.")

    footer_lines = lines[-6:]
    if footer_lines[:5] != ["G28 G91 Z0", "G90", "G28 G91 X0 Y0", "G90", "M30"]:
        raise ValueError(f"{path.name}: footer does not match the expected Fusion layout.")

    cursor = section_start + 2
    setup_lines: List[str] = []
    body_end = len(lines) - 6
    while cursor < body_end and not is_motion_start(lines[cursor]):
        setup_lines.append(lines[cursor])
        cursor += 1

    if not setup_lines:
        raise ValueError(f"{path.name}: missing section setup lines.")
    if cursor >= body_end:
        raise ValueError(f"{path.name}: missing section body lines.")

    return ParsedProgram(
        source=path,
        prologue_lines=lines[3:blank_index],
        footer_lines=footer_lines,
        section=Section(
            source=path,
            operation_comment=operation_comment,
            tool_number=int(tool_call_match.group("number")),
            tool_comment=tool_comment,
            setup_lines=setup_lines,
            body_lines=lines[cursor:body_end],
        ),
    )


def merge_tool_comments(programs: List[ParsedProgram]) -> List[str]:
    ordered_comments: dict[int, str] = {}
    minimum_zmins: dict[int, Optional[float]] = {}

    for program in programs:
        section = program.section
        if section.tool_number not in ordered_comments:
            ordered_comments[section.tool_number] = section.tool_comment
        zmin_match = ZMIN_RE.search(section.tool_comment)
        zmin = float(zmin_match.group(1)) if zmin_match else None
        current = minimum_zmins.get(section.tool_number)
        if current is None or (zmin is not None and zmin < current):
            minimum_zmins[section.tool_number] = zmin

    merged_comments: List[str] = []
    for tool_number, comment in ordered_comments.items():
        zmin = minimum_zmins.get(tool_number)
        if zmin is None or "ZMIN=" not in comment:
            merged_comments.append(comment)
            continue
        updated = ZMIN_RE.sub(f"ZMIN={format_number(zmin)}", comment, count=1)
        merged_comments.append(updated)
    return merged_comments


def format_number(value: float) -> str:
    text = f"{value:.3f}"
    text = text.rstrip("0").rstrip(".")
    return text if text else "0"


def parse_tokens(line: str) -> List[str]:
    return TOKEN_RE.findall(line.upper())


def token_value(token: str) -> float:
    return float(token[1:])


def update_axis(state: MachineState, axis: str, value: float) -> None:
    current = getattr(state, axis.lower())
    if state.abs_mode == "G91" and current is not None:
        setattr(state, axis.lower(), current + value)
    elif state.abs_mode == "G91":
        setattr(state, axis.lower(), None)
    else:
        setattr(state, axis.lower(), value)


def apply_line(state: MachineState, line: str) -> None:
    tokens = parse_tokens(line)
    token_set = set(tokens)
    if "G17" in token_set:
        state.plane = "G17"
    if "G18" in token_set:
        state.plane = "G18"
    if "G19" in token_set:
        state.plane = "G19"
    if "G90" in token_set:
        state.abs_mode = "G90"
    if "G91" in token_set:
        state.abs_mode = "G91"
    if "G93" in token_set:
        state.feed_mode = "G93"
    if "G94" in token_set:
        state.feed_mode = "G94"

    for token in tokens:
        if token in {"G0", "G00"}:
            state.motion_mode = "G0"
        elif token in {"G1", "G01"}:
            state.motion_mode = "G1"
        elif token in {"G2", "G02"}:
            state.motion_mode = "G2"
        elif token in {"G3", "G03"}:
            state.motion_mode = "G3"
        elif re.fullmatch(r"G5[4-9]", token):
            state.wcs = token
        elif token == "M3":
            state.spindle_running = True
            state.spindle_direction = "M3"
        elif token == "M4":
            state.spindle_running = True
            state.spindle_direction = "M4"
        elif token == "M5":
            state.spindle_running = False
        elif token in {"M7", "M8"}:
            state.coolant = token
        elif token == "M9":
            state.coolant = "M9"
        elif token.startswith("S"):
            state.spindle_speed = token[1:]

    if "G28" in token_set or "G30" in token_set:
        for axis in ("X", "Y", "Z"):
            if any(token.startswith(axis) for token in tokens):
                setattr(state, axis.lower(), None)
        return

    for token in tokens:
        axis = token[:1]
        if axis in {"X", "Y", "Z"}:
            update_axis(state, axis, token_value(token))


def should_emit_setup_line(line: str, state: MachineState) -> bool:
    spindle_match = SPINDLE_RE.match(line)
    if spindle_match:
        return not (
            state.spindle_running
            and state.spindle_speed == spindle_match.group("speed")
            and state.spindle_direction == spindle_match.group("direction")
        )

    if WCS_RE.match(line):
        return state.wcs != line

    if line in {"M7", "M8"}:
        return state.coolant != line
    if line == "M9":
        return state.coolant not in {None, "M9"}

    tokens = parse_tokens(line)
    meaningful_tokens = [token for token in tokens if token in {"G17", "G18", "G19", "G90", "G91", "G93", "G94"}]
    if meaningful_tokens and len(meaningful_tokens) == len(tokens):
        for token in meaningful_tokens:
            if token in {"G17", "G18", "G19"} and state.plane != token:
                return True
            if token in {"G90", "G91"} and state.abs_mode != token:
                return True
            if token in {"G93", "G94"} and state.feed_mode != token:
                return True
        return False

    return True


def is_cutting_start(line: str, state: MachineState) -> bool:
    tokens = parse_tokens(line)
    if any(token.startswith("F") for token in tokens):
        return True
    if any(token in {"G0", "G00"} for token in tokens):
        return False
    if any(token in {"G1", "G01", "G2", "G02", "G3", "G03"} for token in tokens):
        return True
    if any(re.fullmatch(r"G8[0-9]", token) for token in tokens):
        return True
    if any(token[:1] in {"X", "Y", "Z"} for token in tokens) and state.motion_mode in {"G1", "G2", "G3"}:
        return True
    return False


def state_signature(state: MachineState) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[float], Optional[float], Optional[float]]:
    return (
        state.motion_mode,
        state.plane,
        state.abs_mode,
        state.feed_mode,
        state.x,
        state.y,
        state.z,
    )


def trim_same_tool_body(body_lines: List[str], state: MachineState) -> List[str]:
    temp_state = replace(state)
    trimmed: List[str] = []

    for index, line in enumerate(body_lines):
        if is_cutting_start(line, temp_state):
            trimmed.extend(body_lines[index:])
            return trimmed

        before = state_signature(temp_state)
        updated_state = replace(temp_state)
        apply_line(updated_state, line)
        after = state_signature(updated_state)
        if after != before:
            trimmed.append(line)
            temp_state = updated_state

    return trimmed


def build_output(programs: List[ParsedProgram], program_name: str) -> List[str]:
    header_tool_comments = merge_tool_comments(programs)
    output_lines: List[str] = ["%", f"({program_name})", *header_tool_comments, *programs[0].prologue_lines, ""]

    state = MachineState()
    for line in programs[0].prologue_lines:
        apply_line(state, line)

    previous_tool: Optional[int] = None

    for index, program in enumerate(programs):
        section = program.section
        tool_change = index == 0 or section.tool_number != previous_tool

        if index > 0 and tool_change:
            if state.coolant not in {None, "M9"}:
                output_lines.append("M9")
                apply_line(state, "M9")
            if state.spindle_running:
                output_lines.append("M5")
                apply_line(state, "M5")
            output_lines.extend(["G28 G91 Z0", "G90", ""])
            apply_line(state, "G28 G91 Z0")
            apply_line(state, "G90")
        elif index > 0:
            output_lines.append("")

        output_lines.append(section.operation_comment)

        if tool_change:
            output_lines.append("M0")
            output_lines.append(f"(MANUAL TOOL CHANGE TO T{section.tool_number})")

        for line in section.setup_lines:
            if tool_change or should_emit_setup_line(line, state):
                output_lines.append(line)
                apply_line(state, line)

        body_lines = section.body_lines
        if not tool_change:
            body_lines = trim_same_tool_body(body_lines, state)
        for line in body_lines:
            output_lines.append(line)
            apply_line(state, line)

        state.tool_number = section.tool_number
        previous_tool = section.tool_number

    output_lines.extend(programs[-1].footer_lines)
    return output_lines


def main() -> None:
    args = parse_args()
    output_path = Path(args.output)
    input_paths = discover_inputs(args.inputs, output_path)
    programs = [parse_program(path) for path in input_paths]
    program_name = args.program_name or output_path.stem
    output_lines = build_output(programs, program_name)
    output_path.write_text("\n".join(output_lines) + "\n")
    print(f"Wrote {output_path} from {len(input_paths)} input files.")


if __name__ == "__main__":
    main()
