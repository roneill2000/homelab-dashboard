// The service catalog rows: [id, name, description, url, category, icon, colour]. Shared by the app (bundled) and
// the server (build.mjs writes the ids to catalog.json, which deploy.py ships for /api/widget), so both count the same services.
export const catalogRows=[
 ['memos','Memos','Notes','https://memos.lan','cloud','book','cyan'],
 ['openwebui','Open WebUI','Chat with every local model','https://ai.lan','ai','terminal','indigo'],
 ['pi','Pi Pocket','Pi coding agent · sessions in the browser','https://pi.lan','ai','terminal','indigo'],
 ['searxng','SearXNG','Private meta-search · DuckDuckGo + API fallback','https://search.lan','cloud','search','cyan'],
  ['pve','Proxmox','Virtual machines & containers','https://proxmox.lan','infra','server','orange'],['unraid','Unraid','Storage & Docker','https://nas.lan','infra','layers','orange'],['scrutiny','Scrutiny','Drive health & temperatures','https://scrutiny.lan','infra','disk','orange'],['syslog','System logs','Central event monitor','https://logs.lan','infra','activity','orange'],
 ['router','Flint 3','Wi-Fi 7 & routing','http://192.168.0.1','network','wifi','green'],['pihole11','Pi-hole primary','DNS filtering · .11','https://pihole.lan/admin','network','shield','green'],['pihole10','Pi-hole replica','DNS filtering · .10','https://pihole2.lan/admin','network','shield','green'],['openspeedtest','LAN speed test','Test your local connection','https://lanspeed.lan','network','activity','green'],['speedtest','Speedtest Tracker','Internet speed history','https://speedtest.lan','network','activity','green'],['netalertx','NetAlertX','Devices on your network','https://netalertx.lan','network','network','green'],['kuma','Uptime Kuma','Service availability','https://kuma.lan','network','activity','green'],['smokeping','SmokePing','Latency & packet-loss graphs','https://smoke.lan','network','activity','green'],['wireguard_ssh','WireGuard','VPN gateway · LXC 117',null,'network','shield','green','192.168.0.30'],
 ['jellyfin','Jellyfin','Movies & TV','https://jellyfin.lan','media','play','purple'],['readarr','Readarr','Books & audiobooks','https://readarr.lan','media','book','purple'],['prowlarr','Prowlarr','Indexer management','https://prowlarr.lan','media','search','purple'],['sabnzbd','SABnzbd','Usenet downloads','https://sab.lan','media','download','purple'],['rdt','RdtClient','Real-Debrid downloads','https://rdt.lan','media','cloud','purple'],['audiobooks','Audiobookshelf','Audiobooks & podcasts','https://audiobooks.lan','media','book','purple'],['flaresolverr','FlareSolverr','Indexer proxy','http://192.168.0.13:8191','media','cloud','purple'],
 ['frigate','Frigate','Local NVR · object detection & recording','https://frigate.lan','media','monitoring','purple'],
 ['minecraft','Minecraft','Java server · .25:25565','http://192.168.0.4/Docker','cloud','game','cyan'],['nexterm','Nexterm','SSH console for every host','https://nexterm.lan','cloud','terminal','cyan'],['files','FileBrowser','Scratch disk file manager','https://files.lan','cloud','folder','cyan'],['glances','Glances','Host telemetry','https://glances.lan','infra','activity','orange'],['lifeboat','Lifeboat','Emergency web terminal · .10','https://lifeboat.lan','infra','terminal','orange']
];

// Model display names, shared by the page (bundled) and the server (build.mjs writes this to
// model-names.json, shipped for /api/widget, so the Android app shows the same names the page shows).
export const modelNames={'qwen3.8-27b':'Qwen3.8 27B','qwen3.8-27b-heretic':'Heretic 27B','qwen4-35b-a3b':'Qwen4 35B','inkling-2-mini':'Inkling 2 Mini','gemma-4-26b-a4b':'Gemma 4 26B','qwen3.8-flash-smart-basalt':'Flash Smart','qwen3.8-flash-basalt':'Flash IQ3 (retired)'};

// Services Ryan stops on purpose: a closed port is their normal state, so the tile reads "Stopped" instead of
// "Unreachable" and the widget does not count them as an up or down service. Keep in step with expected_stopped
// in backend/backend_patch.py (tests/test_expected_stopped.py checks both).
export const expectedStopped=['minecraft'];
