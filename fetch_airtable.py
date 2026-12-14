
import requests
import json
import os
import time
import re
import subprocess
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote


AIRTABLE_TOKEN = os.environ.get("AIRTABLE_PAT")

BASE_IDS = [
    "appjWF7WnC8DRWaXM",  # Original: FixMyDiaper
    "appSQEoBDSbHzPIS2",  # Nova: FixMyDiaper2
]

TABLE_NAME = "FixMyDiaper"

HEADERS = {"Authorization": f"Bearer {AIRTABLE_TOKEN}"}

IMAGE_DIR = os.path.join("images", "berlin")

os.makedirs(IMAGE_DIR, exist_ok=True)


def to_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def stars_from_score10(score):
    if score is None:
        return None

    try:
        s = float(score) / 2.0
    except (TypeError, ValueError):
        return None

    s = max(0.0, min(5.0, s))
    return round(s * 2) / 2


def parse_dt(value):
    if not value:
        return None

    try:
        s = str(value).strip()

        if s.endswith("Z"):
            s = s[:-1] + "+00:00"

        return datetime.fromisoformat(s)

    except Exception:
        return None


def normalize_neighborhood(s):
    if not s:
        return ""

    return re.sub(r"\s*-\s*", "-", str(s).strip())


def slugify(value):
    value = (value or "").strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    value = re.sub(r"[-\s]+", "-", value).strip("-")

    return value or "place"


def get_extension(url, filename=None):
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].lower()

        if ext in ["jpg", "jpeg", "png", "webp"]:
            return "jpg" if ext == "jpeg" else ext

    path = urlparse(url or "").path.lower()

    if path.endswith(".png"):
        return "png"

    if path.endswith(".webp"):
        return "webp"

    return "jpg"


def pick_photo_data(photo_field):
    if not isinstance(photo_field, list) or len(photo_field) == 0:
        return {
            "small": None,
            "large": None,
            "original": None,
            "attachment_id": None,
            "filename": None
        }

    first = photo_field[0] or {}
    thumbs = first.get("thumbnails") or {}

    small = None
    large = None

    if isinstance(thumbs, dict):
        sm = thumbs.get("small")
        lg = thumbs.get("large")

        if isinstance(sm, dict):
            small = sm.get("url")

        if isinstance(lg, dict):
            large = lg.get("url")

    return {
        "small": small,
        "large": large,
        "original": first.get("url"),
        "attachment_id": first.get("id"),
        "filename": first.get("filename")
    }


def download_berlin_photo(photo_data, name, record_id):
    source_url = (
        photo_data.get("large")
        or photo_data.get("original")
        or photo_data.get("small")
    )

    if not source_url:
        return None

    attachment_id = photo_data.get("attachment_id") or "photo"
    ext = get_extension(source_url, photo_data.get("filename"))

    filename = f"{slugify(name)}-{record_id}-{attachment_id}.{ext}"
    filepath = os.path.join(IMAGE_DIR, filename)

    if os.path.exists(filepath):
        return f"/images/berlin/{filename}"

    try:
        res = requests.get(source_url, timeout=30)
        res.raise_for_status()

        with open(filepath, "wb") as f:
            f.write(res.content)

        print(f"[📷] Saved image: {filepath}")

        return f"/images/berlin/{filename}"

    except Exception as e:
        print(f"[!] Failed to download image for {name}: {e}")
        return None


def extract_lat_lon_from_google_maps_url(url):
    if not url:
        return None, None

    try:
        decoded = unquote(str(url))

        match = re.search(
            r"@(-?\d+\.\d+),(-?\d+\.\d+)",
            decoded
        )

        if match:
            return float(match.group(1)), float(match.group(2))

        match = re.search(
            r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",
            decoded
        )

        if match:
            return float(match.group(1)), float(match.group(2))

        parsed = urlparse(decoded)
        query = parse_qs(parsed.query)

        for key in ["q", "query", "ll"]:
            if key in query:
                value = query[key][0]

                match = re.search(
                    r"(-?\d+\.\d+),\s*(-?\d+\.\d+)",
                    value
                )

                if match:
                    return (
                        float(match.group(1)),
                        float(match.group(2))
                    )

    except Exception as e:
        print(f"[!] Could not parse Google Maps URL: {e}")

    return None, None


# ==========================================
# COORDINATE CACHE AND RECOVERY
# ==========================================

def valid_coordinates(place):
    lat = place.get("latitude")
    lon = place.get("longitude")

    return (
        isinstance(lat, (int, float))
        and isinstance(lon, (int, float))
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    )


def load_coordinate_cache():
    if not os.path.exists("places.json"):
        return {}

    with open("places.json", "r", encoding="utf-8") as f:
        previous = json.load(f)

    cache = {
        p["id"]: p
        for p in previous
        if p.get("id") and valid_coordinates(p)
    }

    print(f"[CACHE] Existing coordinates: {len(cache)}")

    # Recover coordinates lost during the December regression.
    if len(previous) - len(cache) > 50:

        def git(*args):
            return subprocess.run(
                ["git", *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True
            ).stdout.strip()

        print("[RECOVERY] Searching Git history...")

        if git("rev-parse", "--is-shallow-repository") == "true":
            git(
                "fetch",
                "--shallow-since=2026-12-07T00:00:00Z",
                "origin",
                "main"
            )

        commits = git(
            "log",
            "--format=%H",
            "HEAD",
            "--",
            "places.json"
        ).splitlines()

        recovered = False

        for commit in commits:
            historical = json.loads(
                git("show", f"{commit}:places.json")
            )

            valid = [
                p for p in historical
                if p.get("id") and valid_coordinates(p)
            ]

            # Identify the healthy December 8 backup.
            if len(historical) == 495 and len(valid) == 466:
                before = len(cache)

                for p in valid:
                    cache.setdefault(p["id"], p)

                print(
                    f"[RECOVERY] Restored "
                    f"{len(cache) - before} coordinates"
                )

                recovered = True
                break

        if not recovered:
            raise RuntimeError(
                "Historical coordinate backup not found. "
                "Export stopped to protect existing data."
            )

    return cache


def normalize_coordinate_address(value):
    value = " ".join(str(value or "").casefold().split())

    return re.sub(r",\s*\d{5}$", "", value)


def same_location(previous, address, city, country):

    def normalize(value):
        return " ".join(str(value or "").casefold().split())

    old_country = normalize(previous.get("country"))
    new_country = normalize(country)

    return (
        normalize_coordinate_address(previous.get("address"))
        == normalize_coordinate_address(address)

        and normalize(previous.get("city"))
        == normalize(city)

        and (
            not old_country
            or not new_country
            or old_country == new_country
        )
    )


# ==========================================
# NOMINATIM GEOCODING
# ==========================================

nominatim_blocked = False


def geocode_address(address):
    global nominatim_blocked

    if nominatim_blocked:
        return None, None

    try:
        url = "https://nominatim.openstreetmap.org/search"

        params = {
            "q": address,
            "format": "json",
            "limit": 1
        }

        res = requests.get(
            url,
            params=params,
            headers={
                "User-Agent": (
                    "FixMyDiaper/1.0 "
                    "(https://fixmydiaper.com)"
                )
            },
            timeout=30
        )

        if res.status_code in (403, 429):
            nominatim_blocked = True

            print(
                f"[NOMINATIM BLOCKED] HTTP {res.status_code}. "
                "Skipping further requests during this run."
            )

        res.raise_for_status()

        data = res.json()

        if data:
            print(f"[✓] Geocoded: {address}")

            return float(data[0]["lat"]), float(data[0]["lon"])

        print(f"[!] No result for address: {address}")

    except Exception as e:
        print(f"[!] Geocode error for '{address}': {e}")

    finally:
        # Respect Nominatim's periodic-script rate limit.
        time.sleep(16)

    return None, None


coordinate_cache = load_coordinate_cache()


# ==========================================
# DEDUPLICATION AND SORTING
# ==========================================

def dedupe_prefer_recent_with_photo(places):
    grouped = {}

    for p in places:
        name = (p.get("name") or "").strip().lower()
        address = (p.get("address") or "").strip().lower()

        if not address:
            key = (
                f"{name}|__noaddr__|"
                f"{(p.get('neighborhood') or '').strip().lower()}"
            )
        else:
            key = f"{name}|{address}"

        grouped.setdefault(key, []).append(p)

    out = []

    for items in grouped.values():
        with_photo = [
            x for x in items
            if x.get("has_photo")
        ]

        if with_photo:
            with_photo.sort(
                key=lambda x: (
                    parse_dt(x.get("created_at")) or datetime.min
                ),
                reverse=True
            )

            out.append(with_photo[0])

        else:
            items.sort(
                key=lambda x: (
                    parse_dt(x.get("created_at")) or datetime.min
                ),
                reverse=True
            )

            out.append(items[0])

    print(f"[✅] Deduped: {len(places)} → {len(out)}")

    return out


def sort_places(places):

    def score(p):
        created = parse_dt(p.get("created_at")) or datetime.min

        has_photo = bool(
            p.get("photo_local_url") or p.get("photo_url")
        )

        has_review = bool(
            (p.get("review") or "").strip()
        )

        return (
            created,
            1 if has_photo else 0,
            1 if has_review else 0
        )

    return sorted(places, key=score, reverse=True)


# ==========================================
# AIRTABLE PAGINATION
# ==========================================

def iter_airtable_pages():
    """Lê todas as páginas de todas as bases."""

    for base_id in BASE_IDS:
        print(f"[...] Fetching base: {base_id}")

        url = f"https://api.airtable.com/v0/{base_id}/{TABLE_NAME}"

        params = {"pageSize": 100}

        while True:
            res = requests.get(
                url,
                headers=HEADERS,
                params=params,
                timeout=30
            )

            data = res.json()

            if "error" in data:
                raise RuntimeError(
                    f"Airtable API error in {base_id}: "
                    f"{data['error']}"
                )

            res.raise_for_status()

            yield data

            if "offset" in data:
                params["offset"] = data["offset"]

                print("[⏭️] More pages...")

            else:
                break


# ==========================================
# PROCESS AIRTABLE RECORDS
# ==========================================

places_all = []

places_berlin_raw = []

print("[...] Starting Airtable fetch...")


for data in iter_airtable_pages():

    records = data.get("records", [])

    print(f"[✓] Received {len(records)} records.")

    for record in records:

        fields = record.get("fields", {})

        name = fields.get("Name", "Unnamed")

        print(f"[🔍] Processing: {name}")

        address = fields.get("Full Address", "")

        city = (fields.get("City", "") or "").strip()

        country = fields.get("Country", "")

        created_at = (
            fields.get("Created at") or record.get("createdTime")
        )

        google_maps_url = fields.get("Google Maps URL", "")


        # ==========================================
        # COORDINATES
        # ==========================================

        lat = None
        lon = None

        previous = coordinate_cache.get(record.get("id"))

        # Reuse existing coordinates if location has not changed.
        if previous and same_location(
            previous, address, city, country
        ):
            lat = previous["latitude"]
            lon = previous["longitude"]

            print(f"[CACHE HIT] {name}")

        # Geocode only when coordinates are missing.
        if lat is None or lon is None:

            if address:
                parts = [address, city, country]

                search_address = ", ".join(
                    str(x).strip()
                    for x in parts
                    if x and str(x).strip()
                )

                lat, lon = geocode_address(search_address)

        # Google Maps remains the fallback.
        if lat is None or lon is None:

            lat_from_url, lon_from_url = (
                extract_lat_lon_from_google_maps_url(
                    google_maps_url
                )
            )

            if (
                lat_from_url is not None
                and lon_from_url is not None
            ):
                lat = lat_from_url
                lon = lon_from_url

                print(
                    f"[✓] Coordinates from Google Maps URL: "
                    f"{name} → {lat}, {lon}"
                )

        if lat is None or lon is None:
            print(
                f"[⚠️ NO COORDINATES] "
                f"{name} | {address}, {city}, {country}"
            )


        # ==========================================
        # OVERALL SCORE
        # ==========================================

        overall_score = fields.get("Overall user experience")

        if overall_score is not None:
            try:
                overall_score = float(overall_score)
            except (TypeError, ValueError):
                overall_score = None


        # ==========================================
        # CHANGING TABLE PHOTOS
        # ==========================================

        photo_field = (
            fields.get("Photo")
            or fields.get("photo")
            or fields.get("Images")
            or fields.get("images")
            or []
        )

        photo_data = pick_photo_data(photo_field)

        photo_small_url = (
            photo_data["small"]
            or photo_data["original"]
        )

        photo_large_url = (
            photo_data["large"]
            or photo_data["original"]
        )

        photo_url = (
            photo_large_url
            or photo_small_url
            or photo_data["original"]
        )

        photo_local_url = None

        if photo_url:
            photo_local_url = download_berlin_photo(
                photo_data=photo_data,
                name=name,
                record_id=record.get("id")
            )

        has_photo = bool(photo_local_url or photo_url)

        if not has_photo:
            print(f"[⚠️ NO PHOTO] {name}")


        # ==========================================
        # KIDS AREA
        # ==========================================

        kids_area_value = fields.get("Kids Area")

        kids_area = (
            str(kids_area_value or "").strip().lower() == "yes"
        )

        kids_area_photo_field = (
            fields.get("Kids Area Photo") or []
        )

        kids_area_photo_data = pick_photo_data(
            kids_area_photo_field
        )

        kids_area_photo_small_url = (
            kids_area_photo_data["small"]
            or kids_area_photo_data["original"]
        )

        kids_area_photo_large_url = (
            kids_area_photo_data["large"]
            or kids_area_photo_data["original"]
        )

        kids_area_photo_url = (
            kids_area_photo_large_url
            or kids_area_photo_small_url
            or kids_area_photo_data["original"]
        )

        kids_area_photo_local_url = None

        if kids_area and kids_area_photo_url:
            kids_area_photo_local_url = download_berlin_photo(
                photo_data=kids_area_photo_data,
                name=f"{name}-kids-area",
                record_id=record.get("id")
            )

        kids_area_review = (
            fields.get("Kids Area Review") or ""
        ).strip()


        # ==========================================
        # REVIEW AND NEIGHBORHOOD
        # ==========================================

        review = (
            fields.get("Changing Table Review") or ""
        ).strip()

        neighborhood = normalize_neighborhood(
            (fields.get("Neighborhood (Berlin)") or "").strip()
        )


        # ==========================================
        # BUILD PLACE
        # ==========================================

        place = {
            "id": record.get("id"),

            "name": name,

            "city": city,

            "country": country,

            "neighborhood": neighborhood,

            "address": address,

            "google_maps_url": google_maps_url,

            "latitude": lat,

            "longitude": lon,

            "type": fields.get("Type", ""),

            "changing_table_location": to_list(
                fields.get("Changing Table Location")
            ),

            "supplies_available": to_list(
                fields.get("Available Supplies")
                or fields.get("Available Suppllies")
            ),

            "changing_table_condition": to_list(
                fields.get("Changing Table Condition")
            ),

            "room_for_stroller": fields.get(
                "Room for a stroller", False
            ),

            "site": fields.get("Site", ""),

            "created_at": fields.get("Created at", ""),

            "date_yyyy_mm_dd": fields.get(
                "Date (YYYY-MM-DD)", ""
            ),

            "photo_small_url": photo_small_url,

            "photo_large_url": photo_large_url,

            "photo_url": photo_url,

            "photo_local_url": photo_local_url,

            "has_photo": has_photo,

            "kids_area": kids_area,

            "kids_area_photo_small_url": kids_area_photo_small_url,

            "kids_area_photo_large_url": kids_area_photo_large_url,

            "kids_area_photo_url": kids_area_photo_url,

            "kids_area_photo_local_url": kids_area_photo_local_url,

            "kids_area_review": kids_area_review,

            "review": review,

            "overall_user_experience": overall_score,

            "stars": stars_from_score10(overall_score),

            "unique_entry": fields.get("Unique entry?", "")
        }

        places_all.append(place)

        if city.lower() == "berlin":
            places_berlin_raw.append(place)


# ==========================================
# FINAL COUNTS
# ==========================================

print(f"[✅] Total places: {len(places_all)}")

print(f"[✅] Berlin raw: {len(places_berlin_raw)}")

valid_count = sum(
    1 for p in places_all
    if valid_coordinates(p)
)

missing_count = len(places_all) - valid_count

unique_pins = len({
    (p["name"], p["latitude"], p["longitude"])
    for p in places_all
    if valid_coordinates(p)
    and p["latitude"]
    and p["longitude"]
})

print(f"[📍] Places with coordinates: {valid_count}")

print(f"[⚠️] Places without coordinates: {missing_count}")

print(f"[📍] Total unique pins: {unique_pins}")


# ==========================================
# EXPORT JSON FILES
# ==========================================

places_all = sort_places(places_all)

places_berlin = dedupe_prefer_recent_with_photo(
    places_berlin_raw
)

places_berlin = sort_places(places_berlin)

print(f"[✅] Berlin deduped: {len(places_berlin)}")


with open("places.json", "w", encoding="utf-8") as f:
    json.dump(
        places_all,
        f,
        ensure_ascii=False,
        indent=2
    )


with open("places-berlin.json", "w", encoding="utf-8") as f:
    json.dump(
        places_berlin,
        f,
        ensure_ascii=False,
        indent=2
    )


print("[🎉] Export done!")
