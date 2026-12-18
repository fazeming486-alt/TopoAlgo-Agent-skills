"""Functional semantics on measured pins, supporting explicit role overrides and safe heuristics."""

import re
from collections import defaultdict

CATEGORY_ALIASES = {
    "mcu": "controller",
    "soc": "controller",
    "mpu": "controller",
    "controller": "controller",
    "half-bridge": "driver",
    "half-bridge-driver": "driver",
    "half_bridge": "driver",
    "half_bridge_driver": "driver",
    "gate-driver": "driver",
    "gate_driver": "driver",
    "driver": "driver",
    "gan": "fet",
    "gan-fet": "fet",
    "gan_fet": "fet",
    "mosfet": "fet",
    "igbt": "fet",
    "fet": "fet",
    "op-amp": "opamp",
    "opamp": "opamp",
    "buck": "buck",
    "boost": "buck",
    "regulator": "buck",
    "ldo": "ldo",
    "linear regulator": "ldo",
    "线性稳压器": "ldo",
    "线性稳压器(ldo)": "ldo",
    "led": "diode",
    "tvs": "diode",
    "diode": "diode",
    "resistor": "resistor",
    "capacitor": "capacitor",
    "inductor": "inductor",
    "bjt": "bjt",
    "sensor": "sensor",
    "dac": "dac",
    "display": "display",
    "logic": "logic",
    "adjuster": "adjuster",
    "transceiver": "transceiver",
    "can": "transceiver",
    "rs485": "transceiver",
    "uart": "transceiver",
    "connector": "connector",
    "header": "connector",
    "pin header": "connector",
    "socket": "connector",
    "receptacle": "connector",
    "terminal": "connector",
    "排针": "connector",
    "排母": "connector",
    "连接器": "connector",
    "usb": "usb",
    "switch": "switch",
    "encoder": "encoder",
    "power-amplifier": "power-amplifier",
    "crystal": "crystal",
    "optocoupler": "isolator",
    "光耦": "isolator",
    "光电耦合器": "isolator",
    "isolator": "isolator",
    "数字隔离器": "isolator",
    "隔离器": "isolator",
    "relay": "relay",
    "继电器": "relay",
    "phy": "transceiver",
    "ethernet": "transceiver",
    "以太网": "transceiver",
    "transformer": "transformer",
    "网络变压器": "transformer",
    "变压器": "transformer",
}

PIN_ROLE_ALIASES = {
    "D": "drain",
    "DRAIN": "drain",
    "S": "source",
    "SOURCE": "source",
    "G": "gate",
    "GATE": "gate",
    "SK": "sense-return",
    "KS": "sense-return",
    "KELVIN": "sense-return",
    "HO": "high-drive",
    "HOSRC": "high-drive",
    "HOSNK": "high-drive",
    "GH": "high-drive",
    "LO": "low-drive",
    "LOSRC": "low-drive",
    "LOSNK": "low-drive",
    "GL": "low-drive",
    "SW": "switch-node",
    "VS": "switch-node",
    "LX": "switch-node",
    "PH": "switch-node",
    "VB": "bootstrap",
    "VBST": "bootstrap",
    "BST": "bootstrap",
    "BOOT": "bootstrap",
    "BOOT0": "boot",
    "HIN": "input",
    "LIN": "input",
    "IN": "input",
    "PWM": "input",
    "SD": "enable",
    "SD#": "enable",
    "EN": "enable",
    "RST": "enable",
    "NRST": "enable",
    "RESET": "enable",
    "RESET#": "enable",
    "FB": "feedback",
    "VFB": "feedback",
    "VCC": "supply",
    "VDD": "supply",
    "VDDA": "supply",
    "VBAT": "supply",
    "VIN": "supply",
    "VBUS": "supply",
    "GND": "return",
    "PGND": "return",
    "AGND": "return",
    "DGND": "return",
    "SGND": "return",
    "GNDA": "return",
    "GNDD": "return",
    "VSS": "return",
    "VSSA": "return",
    "VSSD": "return",
    "PE": "return",
    "DI_GND": "return",
    "DO_GND": "return",
    "GND_ISO": "return",
    "ISO_GND": "return",
    "COM": "return",
    "EP": "ep",
    "NC": "nc",
    "OUT": "output",
    "IN+": "noninverting",
    "+IN": "noninverting",
    "IN-": "inverting",
    "-IN": "inverting",
}


def amplifier_channels(names):
    grouped = defaultdict(lambda: defaultdict(list))
    for q, name in names.items():
        s = name.upper().replace("−", "-").replace(" ", "")
        out = re.fullmatch(r"V?OUT_?([A-Z]|[0-9]+)?", s)
        inp = re.fullmatch(r"([+-]?)IN_?([+-]?)_?([A-Z]|[0-9]+)?([+-]?)", s)
        bare_sign = re.fullmatch(r"([+-])([A-Z]|[0-9]+)?", s)
        if out:
            grouped[out[1] or ""]["output"].append(q)
        elif inp:
            signs = inp[1] + inp[2] + inp[4]
            if len(signs) == 1:
                grouped[inp[3] or ""]["sense" if "-" in signs else "reference"].append(q)
        elif bare_sign:
            grouped[bare_sign[2] or ""]["sense" if bare_sign[1] == "-" else "reference"].append(q)
    return [
        {k: v[0] for k, v in group.items()}
        for key, group in sorted(grouped.items())
        if len(group) == 3 and all(len(v) == 1 for v in group.values())
    ]


def category(card, names, override=None):
    if override and override.get("category"):
        raw = str(override["category"]).strip().casefold()
        return CATEGORY_ALIASES.get(raw, raw)
    n = set(names.values())
    foot = card["footprint"].upper()
    cls_text = " ".join(card.get("classification") or []).upper()
    desc_text = str(card.get("description") or "").upper()
    meta_text = f"{cls_text} {desc_text}"
    if (
        foot.startswith(("CRYSTAL", "OSC", "XTAL"))
        or "晶振" in cls_text
        or "谐振器" in cls_text
        or {"OSC1", "OSC2"} <= n
        or {"XIN", "XOUT"} <= n
        or {"XTAL1", "XTAL2"} <= n
    ):
        return "crystal"
    if {"CC1", "CC2"} <= n:
        return "usb"
    if (
        card.get("kind") == "D"
        or (
            len(names) <= 6
            and (
                foot.startswith(("TVS-", "ESD-"))
                or any(tok in meta_text for tok in ("TVS", "ESD", "瞬态抑制", "静电保护", "浪涌保护"))
            )
        )
    ) and not foot.startswith(("CAP-", "RES-", "IND-", "CONN-", "HDR-")):
        return "diode"
    if not foot.startswith(("CAP-", "RES-", "IND-", "DIO-", "LED-")) and (
        foot.startswith(("CONN-", "HDR-", "PINHDR", "HEADER", "JST", "FPC-", "IDC"))
        or "HEADER" in foot
        or any(tok in cls_text for tok in ("连接器", "排母", "排针", "插座", "CONNECTOR", "PIN HEADER"))
        or (
            card.get("kind") == "IC"
            and len(names) >= 3
            and not foot.startswith(("SW-", "OSC"))
            and not any(tok in cls_text for tok in ("电源", "稳压", "逻辑", "MCU", "单片机", "放大", "驱动", "电容", "电阻", "电感", "开关"))
            and all(re.fullmatch(r"(?:\d+|P\d+|[AB]\d+)", v) for v in names.values())
        )
    ):
        return "connector"
    if ("LDO" in meta_text or "线性稳压" in meta_text or "LINEAR REGULATOR" in meta_text) and not ({"SW", "LX", "PH"} & n):
        return "ldo"
    if len(names) == 2:
        if foot.startswith("CAP-"):
            return "capacitor"
        if foot.startswith("CONN-"):
            return "connector"
        return {"R": "resistor", "L": "inductor", "D": "diode", "C": "capacitor"}.get(
            card["kind"], "unknown"
        )
    if (
        len(names) <= 4
        and (card.get("kind") == "L" or foot.startswith("IND-") or "电感" in meta_text or "INDUCTOR" in meta_text)
        and not ({"SW", "LX", "PH", "FB"} & n)
    ):
        return "inductor"
    if amplifier_channels(names):
        return "opamp"
    for kind, tags in [
        ("buck", "EN FB"),
        ("ldo", "ADJ(GND) VOUT VIN"),
        ("ldo", "ADJ VOUT VIN"),
        ("ldo", "VIN VOUT GND"),
        ("ldo", "VIN VOUT VSS"),
        ("ldo", "IN OUT GND"),
        ("ldo", "IN OUT VSS"),
        ("ldo", "VIN VO GND"),
        ("display", "LEDK LEDA"),
        ("usb", "CC1 CC2"),
        ("dac", "IREF DATA LRCK"),
        ("encoder", "A B C EH"),
        ("logic", "1A 1Y"),
        ("driver", "LIN HIN SW"),
        ("fet", "D S G"),
        ("bjt", "B C E"),
        ("adjuster", "W1 A1 B1"),
        ("controller", "EN IO0"),
        ("power-amplifier", "BST_A OUT_A"),
        ("sensor", "SCL SDA"),
    ]:
        if set(tags.split()) <= n:
            return kind
    if {"HO", "LO"} <= n and (n & {"VS", "SW", "LX"}):
        return "driver"
    if {"TXD", "RXD"} <= n or {"CANH", "CANL"} <= n or {"RO", "DI"} <= n or {"A", "B", "DE"} <= n:
        return "transceiver"
    if {"NRST", "BOOT0"} <= n or any(x.startswith("VDD") for x in n) and any(x.startswith("VSS") for x in n):
        return "controller"
    cls_text = " ".join(card.get("classification") or []).upper()
    if "单片机" in cls_text or "微控制器" in cls_text or "MCU" in cls_text:
        return "controller"
    if "栅极驱动" in cls_text or "半桥驱动" in cls_text:
        return "driver"
    if "GAN" in cls_text or "MOSFET" in cls_text or "场效应" in cls_text:
        return "fet"
    return "switch" if foot.startswith("SW-") else "unknown"


def pin_semantics(card, override=None):
    names = {p["pinNumber"]: p["pinName"].upper() for u in card["units"] for p in u["pins"]}
    kind = category(card, names, override)
    groups = amplifier_channels(names)

    def role(name):
        if kind in ("resistor", "capacitor", "inductor"):
            return "passive"
        if kind == "diode":
            if len(names) == 2:
                return {"K": "cathode", "A": "anode"}.get(name, "unknown")
            if re.fullmatch(r"([APSD]?GND\w*|VSS\w*|COM\w*)", name):
                return "return"
            if re.fullmatch(r"(VBUS|VCC\w*|VDD\w*)", name):
                return "supply"
            return "io"
        if kind == "bjt":
            return {"B": "base", "C": "collector", "E": "emitter"}.get(name, "unknown")
        if kind == "fet":
            return {"G": "gate", "D": "drain", "S": "source", "SK": "sense-return"}.get(name, "exposed")
        if name.rstrip(".") in ("NC", "EP"):
            return name.rstrip(".").lower()
        if re.fullmatch(r"(OSC\d*|XIN|XOUT|XTAL\d*)", name):
            return "xtal"
        if name in ("V-", "VCC-/GND"):
            return "negative-supply"
        if re.fullmatch(r"([APSD]?GND\w*|VSS\w*|SHIELD\w*|SHELL\w*|SHLD\w*)", name):
            return "return"
        if (name == "IN" and kind in ("buck", "ldo")) or re.fullmatch(
            r"(V\+|3V3|VBUS\w*|VCC\+|VCC\w*|[ADPG]?VDD\w*|VBAT)", name
        ):
            return "supply"
        if name in ("VFB", "FB", "FB/SNS", "PGFB"):
            return "feedback"
        if name in ("SW", "VS", "LX", "PH"):
            return "switch-node"
        if name in ("VBST", "VB", "BST"):
            return "bootstrap"
        if name in ("HO", "HOSRC", "HOSNK"):
            return "high-drive"
        if name in ("LO", "LOSRC", "LOSNK"):
            return "low-drive"
        if name in ("EN", "EN/UV", "SD", "SD#", "RESET", "RESET#", "RST", "NRST"):
            return "enable"
        if name in ("VCOML", "VCOMR", "IREF", "VREF", "SET"):
            return "reference"
        if re.fullmatch(r"(IOUT.*|OUT_.*|OUTS|\d+Y|TXD\d*|PG|PGOOD|[HL]O(SRC|SNK))", name):
            return "output"
        if re.fullmatch(r"(\d+A|LRCK|SCK|BCK|DATA|LIN|HIN|IN|INPUT_.*|ILIM|RXD\d*)", name):
            return "input"
        if name.startswith(("SCL", "SDA", "IO", "DP", "DN", "PA", "PB", "PC", "PD")) or name in (
            "CANH",
            "CANL",
            "D+",
            "D-",
            "UD+",
            "UD-",
            "CC1",
            "CC2",
            "RTS#",
            "DTR#",
            "RTS",
            "DTR",
        ):
            return "io"
        return "terminal"

    roles = {q: role(n) for q, n in names.items()}
    for ch in groups:
        for k, q in ch.items():
            roles[q] = {"output": "output", "sense": "inverting", "reference": "noninverting"}[k]

    pin_roles = defaultdict(list)
    fet_names = {"D", "DRAIN", "S", "SOURCE", "G", "GATE", "SK", "KS", "KELVIN"}
    allow_fet_aliases = kind == "fet" or (kind == "unknown" and {"D", "S", "G"} <= set(names.values()))
    for q, n in names.items():
        if n in fet_names and not allow_fet_aliases:
            continue
        if n in PIN_ROLE_ALIASES:
            pin_roles[PIN_ROLE_ALIASES[n]].append(q)

    evidence = "measured pin names and footprint"
    style = "auto"
    if override:
        evidence = "explicit agent semantics"
        if override.get("style"):
            style = str(override["style"]).strip().lower()
        for label, pin_spec in (override.get("pinRoles") or {}).items():
            canonical = PIN_ROLE_ALIASES.get(label.upper(), label.lower())
            pin_list = [str(pin_spec)] if isinstance(pin_spec, (str, int)) else [str(x) for x in pin_spec]
            pin_roles[canonical] = pin_list
            for q in pin_list:
                if q in roles:
                    roles[q] = canonical
        for q, rname in (override.get("pins") or {}).items():
            q = str(q)
            if q in roles:
                canonical = PIN_ROLE_ALIASES.get(str(rname).upper(), str(rname).lower())
                roles[q] = canonical
                if q not in pin_roles[canonical]:
                    pin_roles[canonical].append(q)

    pairs = [
        [q, j]
        for q, s in names.items()
        for j, t in names.items()
        if (s.startswith("IOUT") and s.endswith("+") and t == s[:-1] + "-")
        or (s.startswith("DP") and t == "DN" + s[2:])
    ]
    return dict(
        category=kind,
        style=style,
        pins=roles,
        pinRoles={k: list(dict.fromkeys(v)) for k, v in pin_roles.items()},
        channels=groups,
        differential=pairs,
        polarized=kind == "diode" or card["footprint"].startswith("CAP-TH"),
        evidence=evidence,
        pinSwap=False,
    )
