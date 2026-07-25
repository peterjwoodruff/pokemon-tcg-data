#!/usr/bin/env python3

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
CARD_DIRECTORY = REPO_ROOT / "cards" / "en"
SETS_FILE = REPO_ROOT / "sets" / "en.json"
OUTPUT_DIRECTORY = REPO_ROOT / "cards" / "by-pokemon" / "en"

VARIANT_SUFFIX = re.compile(
    r"(?:\s+|-)(?:ex|gx|v|vmax|vstar|v-union|break|lv\.x|prime|star|δ|★)$",
    re.IGNORECASE,
)

FORM_WORDS = {
    "cloak",
    "form",
    "forme",
    "mask",
    "mega",
    "mode",
    "paldean",
    "rider",
    "strike",
    "style",
}

# These two Pokémon have the same normalized name if their gender symbols
# are removed, so preserve the symbols explicitly.
POKEMON_NAME_OVERRIDES = {
    29: "Nidoran ♀",
    32: "Nidoran ♂",
}


def load_json(path):
    with path.open("r", encoding="utf-8-sig") as file:
        return json.load(file)


def clean_card_name(name):
    """Remove common TCG suffixes such as ex, VMAX, and GX."""
    cleaned = name.strip()

    while True:
        updated = VARIANT_SUFFIX.sub("", cleaned).strip()
        if updated == cleaned:
            return cleaned
        cleaned = updated


def normalized_token(token):
    decomposed = unicodedata.normalize("NFKD", token)
    without_accents = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )
    return without_accents.casefold()


def name_tokens(name):
    raw_tokens = re.findall(r"[^\W_]+", name, flags=re.UNICODE)
    return [(normalized_token(token), token) for token in raw_tokens]


def choose_pokemon_name(card_names):
    """
    Infer a canonical species name from its card names.

    For example, Gengar, Dark Gengar, and Gengar VMAX resolve to Gengar.
    """
    cleaned_names = [clean_card_name(name) for name in card_names]
    counts = Counter(cleaned_names)
    distinct_names = list(counts)

    if len(distinct_names) == 1:
        return distinct_names[0]

    token_sets = [
        {normalized for normalized, _ in name_tokens(name)}
        for name in distinct_names
    ]
    common_tokens = set.intersection(*token_sets)
    meaningful_tokens = common_tokens - FORM_WORDS

    if len(meaningful_tokens) == 1:
        target = next(iter(meaningful_tokens))

        for name in sorted(distinct_names, key=lambda item: (len(item), item)):
            for normalized, original in name_tokens(name):
                if normalized == target:
                    return original

    return min(
        distinct_names,
        key=lambda name: (
            len(name_tokens(name)),
            len(name),
            -counts[name],
            name.casefold(),
        ),
    )


def slugify(name):
    """Convert a Pokémon name into a safe, readable filename."""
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


def natural_sort_key(value):
    parts = re.split(r"(\d+)", str(value))
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in parts
        if part
    )


def card_sort_key(card):
    source = card["_source"]
    source_set = source["set"]

    return (
        source_set.get("releaseDate") or "",
        source_set.get("id") or "",
        natural_sort_key(card.get("number", "")),
        card.get("id", ""),
    )


def build_files():
    sets = load_json(SETS_FILE)
    sets_by_id = {item["id"]: item for item in sets}

    cards_by_number = defaultdict(list)
    names_by_number = defaultdict(list)
    total_cards_read = 0

    for card_file in sorted(CARD_DIRECTORY.glob("*.json")):
        set_id = card_file.stem
        set_data = sets_by_id.get(set_id, {})

        source_set = {
            "id": set_id,
            "name": set_data.get("name"),
            "series": set_data.get("series"),
            "releaseDate": set_data.get("releaseDate"),
        }

        cards = load_json(card_file)

        if not isinstance(cards, list):
            raise ValueError(f"{card_file} does not contain a JSON array")

        for original_card in cards:
            total_cards_read += 1
            pokedex_numbers = original_card.get("nationalPokedexNumbers") or []

            if not pokedex_numbers:
                continue

            card = dict(original_card)
            card["_source"] = {
                "file": f"cards/en/{card_file.name}",
                "set": source_set,
            }

            for pokedex_number in sorted(set(pokedex_numbers)):
                cards_by_number[pokedex_number].append(card)
                names_by_number[pokedex_number].append(original_card["name"])

    generated_files = {}
    used_slugs = {}

    for pokedex_number in sorted(cards_by_number):
        pokemon_name = POKEMON_NAME_OVERRIDES.get(pokedex_number)

        if pokemon_name is None:
            pokemon_name = choose_pokemon_name(
                names_by_number[pokedex_number]
            )

        slug = slugify(pokemon_name)

        if not slug:
            raise ValueError(
                f"Could not create a filename for Pokédex #{pokedex_number}"
            )

        if slug in used_slugs and used_slugs[slug] != pokedex_number:
            raise ValueError(
                f"Filename collision: {slug}.json would represent both "
                f"Pokédex #{used_slugs[slug]} and #{pokedex_number}"
            )

        used_slugs[slug] = pokedex_number
        cards = sorted(cards_by_number[pokedex_number], key=card_sort_key)

        generated_files[f"{slug}.json"] = {
            "_meta": {
                "generated": True,
                "generatedBy": "scripts/generate_by_pokemon.py",
                "generatedFrom": "cards/en/*.json",
            },
            "name": pokemon_name,
            "nationalPokedexNumber": pokedex_number,
            "cardCount": len(cards),
            "cards": cards,
        }

    return generated_files, total_cards_read


def write_files(generated_files):
    OUTPUT_DIRECTORY.mkdir(parents=True, exist_ok=True)

    expected_names = set(generated_files)

    for old_file in OUTPUT_DIRECTORY.glob("*.json"):
        if old_file.name not in expected_names:
            old_file.unlink()

    for filename, contents in generated_files.items():
        output_path = OUTPUT_DIRECTORY / filename

        with output_path.open("w", encoding="utf-8", newline="\n") as file:
            json.dump(contents, file, ensure_ascii=False, indent=2)
            file.write("\n")


def main():
    parser = argparse.ArgumentParser(
        description="Organize English Pokémon card data by Pokémon."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Write the generated files. Without this option, perform a dry run.",
    )
    arguments = parser.parse_args()

    generated_files, total_cards_read = build_files()

    print(f"Read {total_cards_read:,} cards.")
    print(f"Would generate {len(generated_files):,} Pokémon files.")

    gengar = generated_files.get("gengar.json")
    if gengar:
        print(
            f"Gengar check: {gengar['cardCount']:,} cards would be written "
            "to cards/by-pokemon/en/gengar.json."
        )
    else:
        print("Warning: gengar.json was not generated.")

    if arguments.write:
        write_files(generated_files)
        print(f"Wrote files to {OUTPUT_DIRECTORY}")
    else:
        print("Dry run only; no files were changed.")


if __name__ == "__main__":
    main()