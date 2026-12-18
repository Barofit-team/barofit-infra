import datetime
import hashlib
import json
import pathlib
import urllib.error
import urllib.request


def canonical(value):
    if isinstance(value, dict):
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return sorted(
            (canonical(x) for x in value),
            key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False),
        )
    return value


def digest(value):
    return hashlib.sha256(
        json.dumps(
            canonical(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    arguments = parser.parse_args()
    rows = []
    for path in ["/api/v1/routine-templates", "/api/v1/exercises"]:
        try:
            with urllib.request.urlopen(
                "https://api.barofit.cloud" + path, timeout=20
            ) as response:
                data = json.load(response)
            rows.append(
                {
                    "path": path,
                    "status": 200,
                    "topLevelType": type(data).__name__,
                    "itemCount": len(data) if isinstance(data, list) else None,
                    "sha256": digest(data),
                }
            )
        except urllib.error.HTTPError as error:
            rows.append({"path": path, "status": error.code})
    output = {
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "containsNoUserRecords": True,
        "rows": rows,
    }
    (pathlib.Path(arguments.workdir) / "public-catalog-baseline.json").write_text(
        json.dumps(output, indent=2)
    )
    print(json.dumps(rows))
