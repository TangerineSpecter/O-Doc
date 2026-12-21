import type {Coordinates} from '../api/photoCities';

// EXIF GPS IFD 的方向用 ASCII，度、分、秒是三个无符号有理数。
export function readGps(view: DataView, start: number, pointer: number, little: boolean): Coordinates | undefined {
    const base = start + pointer;
    if (!pointer || base + 2 > view.byteLength) return;
    const size = view.getUint16(base, little);
    if (base + 2 + 12 * size > view.byteLength) return;
    const refs = new Map<number, string>();
    const values = new Map<number, number>();
    for (let i = 0; i < size; i++) {
        const offset = base + 2 + i * 12;
        const tag = view.getUint16(offset, little);
        const type = view.getUint16(offset + 2, little);
        const count = view.getUint32(offset + 4, little);
        if ((tag === 1 || tag === 3) && type === 2 && count <= 4 && count > 0) {
            refs.set(tag, String.fromCharCode(view.getUint8(offset + 8)));
        }
        if ((tag === 2 || tag === 4) && type === 5 && count === 3) {
            const pos = start + view.getUint32(offset + 8, little);
            if (pos + 24 > view.byteLength) return;
            const [d, m, s] = [0, 8, 16].map(n => view.getUint32(pos + n, little) / view.getUint32(pos + n + 4, little));
            if (![d, m, s].every(Number.isFinite) || m >= 60 || s >= 60) return;
            values.set(tag, d + m / 60 + s / 3600);
        }
    }
    const lat = values.get(2), lon = values.get(4), ns = refs.get(1), ew = refs.get(3);
    if (lat === undefined || lon === undefined || lat > 90 || lon > 180 || (!lat && !lon)) return;
    if ((ns !== 'N' && ns !== 'S') || (ew !== 'E' && ew !== 'W')) return;
    return {latitude: ns === 'S' ? -lat : lat, longitude: ew === 'W' ? -lon : lon};
}
