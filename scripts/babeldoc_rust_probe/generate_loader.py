"""Generate readers for the pinned Rust IR's serialized fields and constructors.

Read git objects, not mutable working files. The input is upstream codegen output
(not arbitrary Rust); field types are inferred and checked by the Rust compiler.
"""

import argparse
import re
import subprocess
from pathlib import Path

REV = "082cfd5b71eb6372a303dc692102314b7d9f5d43"
STAGES = (
    "LayoutParser",
    "StylesAndFormulas",
    "ParagraphFinder",
    "Translation",
    "Writer",
)
UNUSED_STAGES = ("Parser", "ScanDetection", "AddDebugInformation", "Typesetting")


def generate(source: Path, destination: Path) -> None:
    def read(path):
        return subprocess.check_output(
            ["git", "-C", source, "show", f"{REV}:rust/ir/src/{path}.rs"],
            encoding="utf-8",
        )

    schema = read("generated")
    pools = read("pools")
    lines = ["// Generated from BabelDOC v0.8.1; do not edit."]
    for name in re.findall(r"^pub struct (\w+)\(pub \w+\);", schema, re.M):
        lines.append(f"newtype!({name});")
    for kind, name, body in re.findall(
        r"^pub (struct|enum) (\w+) \{\n(.*?)^\}", schema + "\n" + pools, re.M | re.S
    ):
        if name.startswith(UNUSED_STAGES) or name in (
            "StylePool",
            "FormulaReportError",
            "FormulaDisposition",
            "TranslationParagraph",
        ):
            continue
        if kind == "struct":
            fields = re.findall(r"^    (?:pub )?(\w+):", body, re.M)
            if name.startswith(STAGES):
                lines.append(f"object!({name}({', '.join(fields)}));")
            else:
                lines.append(f"record!({name} {{ {', '.join(fields)} }});")
        else:
            variants = []
            # Each variant in the generated source is either unit, newtype or record.
            for match in re.finditer(
                r"\s*(\w+)(?:\(([^;\n]+?)\)|\s*\{([^}]+)\})?,", body
            ):
                variant, inner, args = match.groups()
                if inner:
                    variant += "(value)"
                if args:
                    variant += " { " + ", ".join(re.findall(r"(\w+):", args)) + " }"
                variants.append(variant)
            lines.append(f"variants!({name} {{ {', '.join(variants)} }});")
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    generate(args.source, args.output)
