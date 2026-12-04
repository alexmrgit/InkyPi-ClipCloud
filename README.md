# InkyPi-ClipCloud

*ClipCloud AI Picture* is a plugin for [InkyPi](https://github.com/fatihak/InkyPi) that puts a new AI picture on your e-ink frame every day, made ahead of time so you never wait for it.

![Eight pictures made by the plugin, simulated on e-ink screens](docs/gallery.png)

*Daily theme pictures made by the plugin. The e-ink look is simulated on a computer with InkyPi's own image steps and the dithering code of the Inky drivers: a 7.3" Spectra 6 color screen (first six) and a black and white screen (last two). More in [docs/gallery](docs/gallery).*

## What it does

- **Picture ideas:** a daily theme (a subject painted in the season, with the day's weather and holidays), a random prompt from your own list, or one prompt with a new variation each time.
- **Made for e-ink:** the default style asks for a flat color illustration, or an ink drawing on black and white screens, and picks a picture size that matches the shape of your screen. Flat colors stay clean after dithering; photo-like pictures turn into noise:

  ![The same scene after Spectra 6 dithering: photo-like on the left, flat illustration on the right](docs/why-eink-look.png)

- **No waiting on the screen:** every refresh shows a picture that is already on the Pi and starts the next one. A picture takes 1 to 15 minutes to make, and you never see that wait. Only the very first picture shows a short "painting" screen, which is replaced on its own when the picture is ready.
- **Free by default:** ClipCloud gives every key 25 free pictures a day. The plugin starts at most 20 new pictures a day (you can change it), and a frame with one new picture a day uses one or two.

## Install

```bash
inkypi plugin install clipcloud_image https://github.com/alexmrgit/InkyPi-ClipCloud
```

No extra Python packages are needed. Open the InkyPi web page and find **ClipCloud AI Picture** in the plugin list.

To update, run the same command again. To remove the plugin:

```bash
inkypi plugin uninstall clipcloud_image
```

## API key

The plugin uses the [ClipCloud API](https://clipcloud.cliplabs.top/docs/) (text to image, 35 styles).

1. Get a free key (it starts with `clip-`) in the [ClipCloud web panel](https://clipcloud.cliplabs.top/panel/) or in the Telegram bot [@clipcloudbot](https://t.me/clipcloudbot).
2. In InkyPi, open **API Keys** (the key icon on the main page) and add `CLIPCLOUD_API_KEY` with your key. Or add a line to the `.env` file in the InkyPi folder:
   ```
   CLIPCLOUD_API_KEY=clip-your-key
   ```

The key stays on your Pi and is sent only to ClipCloud.

**Limits and cost:** 25 free pictures a day per key. If you top up, the paid balance is used first: the default style costs 1 to 1.5 credits, about $0.003 per picture, depending on the shape of the screen. Large 13.3" panels get a bigger picture for 1.8 to 3.6 credits ([prices](https://clipcloud.cliplabs.top/pricing/)).

### Other ways to pay

Under **More settings > Pay with** you can pay for the same pictures through a marketplace account instead of a ClipCloud key:

| Pay with | Key in InkyPi | Where to get it |
|---|---|---|
| ClipCloud key (default) | `CLIPCLOUD_API_KEY` | [ClipCloud panel](https://clipcloud.cliplabs.top/panel/) or [@clipcloudbot](https://t.me/clipcloudbot) |
| api.market | `API_MARKET_KEY` | [ClipCloud on api.market](https://api.market/store/cliplabs/clipcloud) |
| Apify | `APIFY_TOKEN` | [ClipCloud Image Generator on Apify](https://apify.com/cliplabs/clipcloud-image-generator), pay per picture, from $0.002 |

Marketplaces have their own prices. The 25 free pictures a day come with a ClipCloud key.

## Settings

![Settings page with the daily theme](docs/settings_daily.png)

- **Picture ideas:** daily theme, random from your list, or one prompt.
- **Daily theme:** leave *Subjects* empty for 30 built-in ones (lighthouse, fox, harbor, mountain village and so on) or write your own, one per line. The weather comes from [Open-Meteo](https://open-meteo.com/) (free, no key) for the day the picture will be shown. Leave *Location* empty to use the location of your Weather plugin.
- **Style:** *Best for e-ink* is the default. You can also pick watercolor, pop art, anime, pixel art, old photo and more; these keep their own look.
- **Screen:** color (6 or 7 colors) or black and white.
- **Fit:** fill the screen, or show the whole picture with blurred or white edges.
- **More settings:** how to pay, the daily limit, and what to avoid in the picture (text and watermarks by default).

The status box at the top shows the picture on screen, the next one in the making, free pictures left today and the last problem, if any.

![Status box with the picture on screen and the next one ready](docs/settings.png)

### How often you get a new picture

Use InkyPi's own refresh settings when you add the plugin to a playlist. For a picture of the day, choose *Daily at*, for example 07:00. Each refresh shows the prepared picture and starts the next one, so the next picture is ready long before the next refresh. The *Display Now* button next to the plugin on the Playlists page switches to the prepared picture right away.

## If something is wrong

The status box at the top of the settings page says what happened. Common cases:

- **"Add CLIPCLOUD_API_KEY on the API Keys page":** the key is missing or has a typo in its name.
- **"Daily limit reached":** the plugin started as many pictures today as *More settings > New pictures a day* allows. The next one starts tomorrow.
- **"No free ClipCloud images left today":** the key used its 25 free pictures (maybe in other apps too). The frame keeps the current picture until tomorrow.
- **"The content filter blocked this prompt":** with *One prompt*, the plugin does not send that prompt again until you change it. With a list, the blocked prompt is skipped. With the daily theme, the next subject is used.
- **"No picture yet" on the screen:** the first picture could not be made. The reason is on the screen and in the status box; the plugin tries again on its own.

If there is no connection when a picture should start, the plugin tries again every 10 minutes. If the connection drops after the request was sent, the plugin does not send it again on its own for an hour, so you are never charged twice. A picture that is not ready after 30 minutes is dropped.

## Privacy

- Your prompts go to ClipCloud (or to the marketplace you pay with).
- The location for the weather goes to Open-Meteo.
- Pictures are kept on the Pi in `src/static/images/plugins/clipcloud_image/`, the queue in `src/config/clipcloud_image/`. Both survive a plugin update.

## Development

Tested with InkyPi `2099411` (2026-11-04) in dev mode (`python src/inkypi.py --dev`, mock display) with all three ways to pay. Not yet tested on a real Raspberry Pi and e-ink screen: reports are welcome.

- `tests/`: offline tests of the picture queue: `INKYPI_SRC=/path/to/InkyPi/src python -m pytest tests`
- `tools/eink_preview.py`: shows how any picture looks after InkyPi's pipeline and the Inky Spectra 6, Inky 7-color and black and white drivers.
- `tools/style_test.py`, `tools/gallery.py`: the style test and the gallery above (they need `CLIPCLOUD_API_KEY`).

## Status

Actively maintained. Issues and pull requests are welcome.

## License

MIT, see [LICENSE](LICENSE).
