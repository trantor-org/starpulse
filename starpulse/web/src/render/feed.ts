export const finished = (iso: string) => (iso ? Date.parse(iso) / 1000 : NaN);
