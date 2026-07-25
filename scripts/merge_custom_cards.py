#!/usr/bin/env python3

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "cards" / "Custom Pokemon Cards"
DEFAULT_OUTPUT = REPO_ROOT / "cards" / "custom" / "en"

OLD_FILENAME = re.compile(r"^\d{3}_.+\.json$", re.IGNORECASE)
NEW_FILENAME = re.compile(
    r"^(?P<number>\d+)-(?P<total>\d+)-(?P<slug>.+)\.json$",
    re.IGNORECASE,
)

# These fields contain embedded image data that is useful to the card editor
# but not to a text-oriented research repository.
IMAGE_PAYLOAD_FIELDS = {
    "images",
    "prevolveImage",
}


@dataclass(frozen=True)
class CardRecord:
    path: Path
    card_number: int
    total_in_set: int
    name: str
    set_code: str
    target_filename: str
    is_updated: bool

    @property
    def identity(self):
        return (
            self.set_code.casefold(),
            self.total_in_set,
            self.card_number,
        )


def slugify(name):
    value = name.replace("♀", "-f").replace("♂", "-m")
    value = value.replace("'", "").replace("’", "")

    decomposed = unicodedata.normalize("NFKD", value)
    value = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )

    value = value.casefold()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def required_integer(data, field, path):
    try:
        return int(data[field])
    except KeyError as error:
        raise ValueError(f"{path.name}: missing required field {field!r}") from error
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"{path.name}: {field!r} must contain an integer"
        ) from error


def load_record(path):
    with path.open("r", encoding="utf-8-sig") as file:
        data = json.load(file)

    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: top-level JSON value must be an object")

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{path.name}: missing a usable card name")

    card_number = required_integer(data, "cardNumber", path)
    total_in_set = required_integer(data, "totalInSet", path)
    set_code = str(data.get("customSetIconText") or "").strip()
    slug = slugify(name)

    if not slug:
        raise ValueError(f"{path.name}: could not create a filename from {name!r}")

    target_filename = f"{card_number}-{total_in_set}-{slug}.json"

    if NEW_FILENAME.fullmatch(path.name):
        is_updated = True
    elif OLD_FILENAME.fullmatch(path.name):
        is_updated = False
    else:
        raise ValueError(
            f"{path.name}: filename is neither recognized old nor new format"
        )

    return CardRecord(
        path=path,
        card_number=card_number,
        total_in_set=total_in_set,
        name=name.strip(),
        set_code=set_code,
        target_filename=target_filename,
        is_updated=is_updated,
    )


def validate_new_filenames(records):
    mismatches = [
        record
        for record in records
        if record.is_updated
        and record.path.name.casefold() != record.target_filename.casefold()
    ]

    if not mismatches:
        return

    examples = "\n".join(
        f"  {record.path.name} -> expected {record.target_filename}"
        for record in mismatches[:10]
    )
    remaining = len(mismatches) - 10
    suffix = f"\n  ...and {remaining} more" if remaining > 0 else ""

    raise ValueError(
        "Some updated filenames do not match the inferred naming formula:\n"
        f"{examples}{suffix}"
    )


def remove_image_payloads(value, removed_fields):
    if isinstance(value, dict):
        cleaned = {}

        for key, child in value.items():
            if key in IMAGE_PAYLOAD_FIELDS:
                removed_fields[key] += 1
                continue

            cleaned[key] = remove_image_payloads(child, removed_fields)

        return cleaned

    if isinstance(value, list):
        return [
            remove_image_payloads(child, removed_fields)
            for child in value
        ]

    return value


def prepare_sanitized_output(selected):
    prepared_files = {}
    removed_fields = Counter()
    original_size = 0
    sanitized_size = 0

    for record in selected.values():
        with record.path.open("r", encoding="utf-8-sig") as file:
            data = json.load(file)

        cleaned = remove_image_payloads(data, removed_fields)
        content = (
            json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")

        prepared_files[record.target_filename] = content
        original_size += record.path.stat().st_size
        sanitized_size += len(content)

    return (
        prepared_files,
        removed_fields,
        original_size,
        sanitized_size,
    )


def format_megabytes(size):
    return f"{size / (1024 * 1024):,.2f} MB"


def choose_records(records):
    records_by_identity = defaultdict(lambda: {"original": [], "updated": []})

    for record in records:
        category = "updated" if record.is_updated else "original"
        records_by_identity[record.identity][category].append(record)

    selected = {}
    replacements = []
    original_only = []
    updated_only = []

    for identity, versions in records_by_identity.items():
        originals = versions["original"]
        updates = versions["updated"]

        if len(originals) > 1:
            names = ", ".join(record.path.name for record in originals)
            raise ValueError(
                f"Multiple original files represent {identity}: {names}"
            )

        if len(updates) > 1:
            names = ", ".join(record.path.name for record in updates)
            raise ValueError(
                f"Multiple updated files represent {identity}: {names}"
            )

        if updates:
            chosen = updates[0]
            if originals:
                replacements.append((originals[0], chosen))
            else:
                updated_only.append(chosen)
        else:
            chosen = originals[0]
            original_only.append(chosen)

        collision_key = chosen.target_filename.casefold()
        previous = selected.get(collision_key)

        if previous and previous.identity != chosen.identity:
            raise ValueError(
                f"Output collision: {previous.path.name} and {chosen.path.name} "
                f"would both become {chosen.target_filename}"
            )

        selected[collision_key] = chosen

    return selected, replacements, original_only, updated_only


def print_summary(
    records,
    selected,
    replacements,
    original_only,
    updated_only,
    output_directory,
    removed_fields,
    original_size,
    sanitized_size,
):
    original_count = sum(not record.is_updated for record in records)
    updated_count = sum(record.is_updated for record in records)

    print(f"Original-format files: {original_count:,}")
    print(f"Updated-format files:  {updated_count:,}")
    print(f"Updated cards replacing originals: {len(replacements):,}")
    print(f"Cards retained from originals:    {len(original_only):,}")
    print(f"Updated-only cards:                {len(updated_only):,}")
    print(f"Unique output cards:               {len(selected):,}")
    print(f"Output directory: {output_directory}")
    print("\nSanitization:")
    for field in sorted(removed_fields):
        print(f"  Removed {field!r} fields: {removed_fields[field]:,}")
    print(f"  Selected source size: {format_megabytes(original_size)}")
    print(f"  Cleaned output size:  {format_megabytes(sanitized_size)}")
    print(
        "  Estimated reduction: "
        f"{format_megabytes(original_size - sanitized_size)}"
    )

    victreebel_records = [
        record
        for record in records
        if "victreebel" in record.name.casefold()
    ]

    if victreebel_records:
        print("\nVictreebel examples:")
        for record in sorted(
            victreebel_records,
            key=lambda item: (item.card_number, item.path.name),
        ):
            status = "updated" if record.is_updated else "original"
            print(
                f"  [{status}] {record.path.name} "
                f"-> {record.target_filename}"
            )

    print("\nFirst five selected files:")
    for record in sorted(
        selected.values(),
        key=lambda item: (
            item.total_in_set,
            item.card_number,
            item.target_filename,
        ),
    )[:5]:
        source_type = "updated" if record.is_updated else "original"
        print(
            f"  [{source_type}] {record.path.name} "
            f"-> {record.target_filename}"
        )


def write_output(prepared_files, output_directory):
    output_directory.mkdir(parents=True, exist_ok=True)
    expected_names = {
        filename.casefold()
        for filename in prepared_files
    }

    stale_files = [
        path
        for path in output_directory.glob("*.json")
        if path.name.casefold() not in expected_names
    ]

    for stale_file in stale_files:
        stale_file.unlink()

    for filename, content in prepared_files.items():
        destination = output_directory / filename
        destination.write_bytes(content)

    return len(stale_files)


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Merge original and updated custom-card JSON files. Updated-format "
            "files take precedence, while original-only cards are retained and "
            "renamed to the updated filename format."
        )
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help=f"Mixed source directory (default: {DEFAULT_SOURCE})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Clean merged output directory (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=(
            "Write the merged files. Without this option, perform a dry run. "
            "Writing never modifies source files."
        ),
    )
    arguments = parser.parse_args()

    source_directory = arguments.source.resolve()
    output_directory = arguments.output.resolve()

    if source_directory == output_directory:
        raise ValueError("Source and output directories must be different")

    if not source_directory.is_dir():
        raise FileNotFoundError(
            f"Source directory does not exist: {source_directory}"
        )

    source_files = sorted(source_directory.glob("*.json"))
    if not source_files:
        raise FileNotFoundError(
            f"No JSON files found in {source_directory}"
        )

    records = [load_record(path) for path in source_files]
    validate_new_filenames(records)

    selected, replacements, original_only, updated_only = choose_records(records)
    (
        prepared_files,
        removed_fields,
        original_size,
        sanitized_size,
    ) = prepare_sanitized_output(selected)

    print_summary(
        records,
        selected,
        replacements,
        original_only,
        updated_only,
        output_directory,
        removed_fields,
        original_size,
        sanitized_size,
    )

    if arguments.write:
        stale_count = write_output(prepared_files, output_directory)
        print(
            f"\nWrote {len(prepared_files):,} cleaned files; "
            f"removed {stale_count:,} stale output files."
        )
        print("The mixed source directory was not modified.")
    else:
        print("\nDry run only; no files were changed.")


if __name__ == "__main__":
    main()