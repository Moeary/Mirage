"""Simple RTT-feature statistical baseline; no target position or hidden truth."""

import numpy as np

from backend.geolocation.geometry import distance_km


def rtt_centroid(vps, rtts):
    if len(vps) < 3 or len({(v.lat, v.lon) for v in vps}) < 3:
        return {"status": "insufficient_geometry", "estimate": None}
    order, seen = [], set()
    for i in np.argsort(rtts):
        location = (vps[i].lat, vps[i].lon)
        if location not in seen:
            seen.add(location)
            order.append(i)
        if len(order) == 3:
            break
    selected = [vps[i] for i in order]
    lat = np.deg2rad([v.lat for v in selected])
    lon = np.deg2rad([v.lon for v in selected])
    vectors = np.column_stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)])
    weights = 1 / np.maximum(np.asarray(rtts)[order], 1)
    point = np.average(vectors, axis=0, weights=weights)
    if np.linalg.norm(point) < 1e-7:
        return {"status": "degenerate_geometry", "estimate": None}
    latitude = float(np.rad2deg(np.arctan2(point[2], np.hypot(point[0], point[1]))))
    longitude = float(np.rad2deg(np.arctan2(point[1], point[0])))
    return {
        "status": "statistical_heuristic",
        "estimate": {"lat": latitude, "lon": longitude},
        "selected_vp_ids": [v.id for v in selected],
        "landmark_spread_km": float(
            np.average(
                distance_km(np.rad2deg(lat), np.rad2deg(lon), latitude, longitude), weights=weights
            )
        ),
        "reason": "Inverse-RTT spherical centroid of three fastest landmarks; not a confidence region or trained ground truth model",
    }
