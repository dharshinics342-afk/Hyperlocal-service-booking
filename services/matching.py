"""Worker matching and hourly cost calculations."""

import math


EARTH_RADIUS_KM = 6371.0
LOCATION_RANGE_KM = 50.0


def distance_km(latitude_a, longitude_a, latitude_b, longitude_b):
    """Return great-circle distance between two points, or None if unknown."""
    if None in (latitude_a, longitude_a, latitude_b, longitude_b):
        return None
    lat_a, lon_a, lat_b, lon_b = map(math.radians, (latitude_a, longitude_a, latitude_b, longitude_b))
    lat_delta = lat_b - lat_a
    lon_delta = lon_b - lon_a
    haversine = math.sin(lat_delta / 2) ** 2 + math.cos(lat_a) * math.cos(lat_b) * math.sin(lon_delta / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, haversine)))


def rank_workers(workers, customer_latitude=None, customer_longitude=None):
    """Rank matching workers by skill, distance, rating, and current availability.

    The input list is already filtered to the requested skill. Available workers
    are ranked ahead of unavailable workers; missing location or rating data is
    treated as neutral so new workers are not automatically excluded.
    """
    ranked = []
    for worker in workers:
        distance = distance_km(
            worker["latitude"], worker["longitude"], customer_latitude, customer_longitude
        )
        location_score = 0.5 if distance is None else max(0.0, 1.0 - distance / LOCATION_RANGE_KM)
        rating_score = 0.5 if worker["rating"] is None else max(0.0, min(1.0, worker["rating"] / 5.0))
        available = bool(worker["is_available"])
        skill_score = 1.0
        score = 50 * skill_score + 25 * location_score + 15 * rating_score + 10 * int(available)
        item = dict(worker)
        item.update(
            distance_km=distance,
            available=available,
            recommendation_score=round(score, 1),
        )
        ranked.append(item)

    return sorted(
        ranked,
        key=lambda item: (
            not item["available"],
            -item["recommendation_score"],
            item["full_name"].casefold(),
        ),
    )


def estimate_hourly_cost(hourly_rate, duration_hours):
    """Calculate one worker's estimate from an hourly rate and duration."""
    return round(float(hourly_rate) * float(duration_hours), 2)

