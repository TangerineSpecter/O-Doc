import type {CityCandidate, GeoLocation} from '../types/api/setting';
import type {Coordinates} from '../api/photoCities';

export const boundCity = (cities: GeoLocation[], candidate: CityCandidate) =>
    cities.find(city => city.bindings.some(item => item.geonameId === candidate.geonameId));

export function matches(city: GeoLocation, text: string) {
    return [city.country, city.city, ...city.bindings.flatMap(b => [b.originalName, b.geonameName, b.adminName])]
        .some(name => name.toLowerCase().includes(text.trim().toLowerCase()));
}

export function possibleMatch(city: GeoLocation, candidate: CityCandidate) {
    if (city.country !== candidate.country && !city.bindings.some(b => b.countryCode === candidate.countryCode)) return false;
    if ([candidate.geonameName, candidate.originalName, candidate.adminName].includes(city.city)) return true;
    // 距离只用于提示，不能据此决定行政归属。
    const dy = Number(city.latitude) - Number(candidate.latitude);
    const dx = (Number(city.longitude) - Number(candidate.longitude)) * Math.cos(Number(city.latitude) * Math.PI / 180);
    return Math.hypot(dx, dy) * 111 < 25;
}

export function gpsKey(points: Coordinates[]) {
    return [...new Set(points.map(p => [p.latitude.toFixed(4), p.longitude.toFixed(4)].join(',')))].sort().join(';');
}
