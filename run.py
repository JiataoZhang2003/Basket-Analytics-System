"""Start the local dashboard or build a database from a CSV."""

import argparse
import json
from pathlib import Path

from basket.domain import CsvLoader, ValidationError, integer
from basket.repository import BasketRepository
from basket.web import serve


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=root / "config.json")
    parser.add_argument("--database", type=Path, help="Use a separate working database")
    parser.add_argument("--port", type=int)
    parser.add_argument("--import-csv", type=Path, help="Import from a file and exit")
    args = parser.parse_args()

    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        basedir = args.config.resolve().parent
        repo = BasketRepository(args.database or basedir / config["database"])
        if args.import_csv:
            result = repo.load(CsvLoader().read(args.import_csv.read_bytes()), args.import_csv.name)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        port = integer(args.port if args.port is not None else config["port"], 1, 65535, "Port")
        page_size = integer(config["page_size"], 1, 100, "Page size")
        limit = integer(config["max_upload_bytes"], 1, 100000000, "Upload limit")
        serve(repo, basedir / config["default_csv"], port, page_size, limit)
    except KeyboardInterrupt:
        return 0
    except (ValidationError, OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Basket Analytics: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
