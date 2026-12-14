"""
Find out which companies are worth adding to config.py.

Give it company names. For each one it tries the likely Greenhouse and Lever
board names, and for every board that exists it prints how many open jobs
match your title filters (so you can skip companies with nothing relevant).

    python check_boards.py "Arctic Wolf" Expel "Red Canary" Huntress
    python check_boards.py --config      test every board already listed in config.py

Then copy the printed lines into GREENHOUSE or LEVER in config.py.
"""

import sys

import config
import fetchers
import job_scanner


def slug_guesses(name: str) -> list[str]:
    n = name.lower().strip()
    guesses = [n.replace(" ", ""), n.replace(" ", "-"), n.split()[0]]
    return list(dict.fromkeys(guesses))  # drop duplicates, keep order


def relevant(jobs: list[dict]) -> list[dict]:
    return [j for j in jobs if job_scanner.filter_reason(j) is None]


SYSTEMS = (("greenhouse", fetchers.fetch_greenhouse),
           ("lever", fetchers.fetch_lever),
           ("ashby", fetchers.fetch_ashby))


def check_config() -> None:
    """Test every board named in config.py, so you can delete the dead ones."""
    listed = ([("greenhouse", s, fetchers.fetch_greenhouse) for s in config.GREENHOUSE]
              + [("lever", s, fetchers.fetch_lever) for s in config.LEVER]
              + [("ashby", s, fetchers.fetch_ashby) for s in getattr(config, "ASHBY", [])])
    dead = []
    for kind, slug, fetch in listed:
        try:
            jobs = fetch(slug)
        except Exception:
            dead.append(f"{kind}/{slug}")
            print(f"  no board   {kind}/{slug}")
            continue
        print(f"  ok         {kind}/{slug}: {len(jobs)} jobs, {len(relevant(jobs))} match your filters")
    if dead:
        print(f"\nNot found (safe to delete from config.py): {', '.join(dead)}")


def main() -> None:
    names = sys.argv[1:]
    if names == ["--config"]:
        return check_config()
    if not names:
        raise SystemExit('Usage: python check_boards.py "Arctic Wolf" Expel Huntress')

    for name in names:
        found = False
        for kind, fetch in SYSTEMS:
            for slug in slug_guesses(name):
                try:
                    jobs = fetch(slug)
                except Exception:
                    continue  # no board under that name
                found = True
                hits = relevant(jobs)
                print(f"{name}: {kind}/{slug} has {len(jobs)} jobs, {len(hits)} match your filters")
                for j in hits[:5]:
                    print(f"      - {j['title']}  ({j['location']})")
                break  # stop guessing once this system works for the company
        if not found:
            print(f"{name}: no Greenhouse, Lever or Ashby board found "
                  "(they may use another system, or a different name)")


if __name__ == "__main__":
    main()
