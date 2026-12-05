from pathlib import Path
from secrets import token_hex

ROOT = Path(__file__).resolve().parents[2]


def main():
    for name in (".budget_secret", ".auth_secret", ".web_session_secret"):
        path = ROOT / name
        try:
            with path.open("x", encoding="utf-8") as file:
                file.write(token_hex(32) + "\n")
            print(f"Created {name}")
        except FileExistsError:
            if not path.read_text().strip():
                raise RuntimeError(f"{name} is empty; replace it before running the demo")
            print(f"Kept existing {name}")


if __name__ == "__main__":
    main()
