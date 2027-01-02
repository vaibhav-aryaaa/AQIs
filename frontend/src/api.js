export function getApiBase() {
  const envUrl = import.meta.env.VITE_API_URL;
  if (envUrl) return envUrl;
  if (typeof window !== 'undefined' && window.location.hostname.endsWith('vercel.app')) {
    return 'https://smartaqi-backend.onrender.com';
  }
  return '';
}

export const API_BASE = getApiBase();

export function getWsUrl() {
  const apiBaseUrl = getApiBase();
  if (apiBaseUrl) {
    try {
      const urlObj = new URL(apiBaseUrl);
      const wsProtocol = urlObj.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${urlObj.host}/api/ws`;
    } catch (e) {
      // Fall through to current host
    }
  }
  const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${wsProtocol}//${window.location.hostname}:8000/api/ws`;
}
