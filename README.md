# indotv

indonesian tv playlist from [iptv-org](https://github.com/iptv-org/iptv/blob/master/streams/id.m3u). a script checks the streams and saves the ones that pass to `indotv.m3u`.

channel logos come from [iptv-org's logo list](https://raw.githubusercontent.com/iptv-org/database/refs/heads/master/data/logos.csv). the script adds a matching `tvg-logo` link when it finds one. existing logos stay as they are, and channels without a match still stay in the playlist. it only downloads the csv; your player loads the images.

when a channel needs a referrer or user-agent, the output includes it as inline `#EXTINF` attributes, `#EXTVLCOPT` lines, and `#EXTHTTP` json. different players read different formats. the checker reads all three too, with VLC options taking priority over json, then inline attributes. channels without explicit headers are left alone.

paste this into your iptv player playlist:

```text
https://raw.githubusercontent.com/UserGhost411/indotv/main/indotv.m3u
```

updates daily around 07:00 WIB (Asia/Jakarta, UTC+7) through github actions. sometimes it runs a bit late. you can also run it manually from the Actions tab.

to update it locally, you just need python. no extra packages.

```sh
python check_m3u.py
```

some channels aren't online 24/7, and passing the check doesn't guarantee it'll play on your connection. if a channel disappears, it might come back on the next update.

## about the streams

this is just a processing script. it gets a playlist from [iptv-org](https://github.com/iptv-org/iptv), checks the links, and saves a filtered copy. i don't host or rebroadcast the tv streams, and i don't own the channels or their content.

the stream links and channel info come from that upstream project. the broadcasts, logos, and other third-party material belong to their respective rights holders. a link passing the check doesn't mean it's licensed for you to watch, copy, or redistribute. make sure you have permission for your use.

everything here is provided as is, with no guarantee that a stream works or is authorized. this notice doesn't override applicable law or anyone else's rights.

## license

This project is licensed under the [MIT license](LICENSE) - see the [LICENSE](LICENSE) file for details.

that license only covers my work here. it doesn't give you rights to third-party playlists, channel info, logos, or stream content. keep any upstream notices and follow the terms that apply to those materials.
