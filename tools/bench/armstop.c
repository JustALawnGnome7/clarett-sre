// SPDX-License-Identifier: GPL-2.0-only
/*
 * Arm and stop the stream engine without ever starting a stream, the way a
 * sound server probes a card at attach: open playback and capture, set
 * hw_params (which prepares, and the first prepare arms the engine), close.
 * Repeats N times, rotating which direction opens and closes first.
 *
 *   gcc -O2 -o armstop armstop.c -lasound
 *   ./armstop hw:<card>,0 [cycles=200] [rate=48000] [gap_ms=0]
 *
 * Watch the kernel log for "DMAR" (Intel IOMMU) or "IO_PAGE_FAULT" (AMD)
 * naming the unit, and afterwards check the engine still streams.
 */
#include <alsa/asoundlib.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static snd_pcm_t *open_dir(const char *dev, snd_pcm_stream_t dir,
			   unsigned int rate)
{
	snd_pcm_hw_params_t *hw;
	snd_pcm_t *pcm;
	unsigned int ch;
	int err;

	err = snd_pcm_open(&pcm, dev, dir, 0);
	if (err < 0) {
		fprintf(stderr, "open %s: %s\n",
			dir == SND_PCM_STREAM_PLAYBACK ? "playback" : "capture",
			snd_strerror(err));
		return NULL;
	}
	snd_pcm_hw_params_alloca(&hw);
	snd_pcm_hw_params_any(pcm, hw);
	snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED);
	snd_pcm_hw_params_set_format(pcm, hw, SND_PCM_FORMAT_S32_LE);
	snd_pcm_hw_params_get_channels_max(hw, &ch);
	snd_pcm_hw_params_set_channels(pcm, hw, ch);
	snd_pcm_hw_params_set_rate(pcm, hw, rate, 0);
	err = snd_pcm_hw_params(pcm, hw);	/* prepares */
	if (err < 0) {
		fprintf(stderr, "hw_params: %s\n", snd_strerror(err));
		snd_pcm_close(pcm);
		return NULL;
	}
	return pcm;
}

int main(int argc, char **argv)
{
	const char *dev = argc > 1 ? argv[1] : "hw:0,0";
	int cycles = argc > 2 ? atoi(argv[2]) : 200;
	unsigned int rate = argc > 3 ? atoi(argv[3]) : 48000;
	int gap_ms = argc > 4 ? atoi(argv[4]) : 0;
	struct timespec gap = { gap_ms / 1000, (gap_ms % 1000) * 1000000L };
	int i, fails = 0;

	for (i = 0; i < cycles; i++) {
		int pfirst = i & 1, pclose = (i >> 1) & 1;
		snd_pcm_t *p, *c;

		if (pfirst) {
			p = open_dir(dev, SND_PCM_STREAM_PLAYBACK, rate);
			c = open_dir(dev, SND_PCM_STREAM_CAPTURE, rate);
		} else {
			c = open_dir(dev, SND_PCM_STREAM_CAPTURE, rate);
			p = open_dir(dev, SND_PCM_STREAM_PLAYBACK, rate);
		}
		if (!p || !c)
			fails++;
		if (pclose) {
			if (p)
				snd_pcm_close(p);
			if (c)
				snd_pcm_close(c);
		} else {
			if (c)
				snd_pcm_close(c);
			if (p)
				snd_pcm_close(p);
		}
		if (gap_ms)
			nanosleep(&gap, NULL);
	}
	printf("%d cycles at %u Hz, %d failed opens\n", cycles, rate, fails);
	return fails ? 1 : 0;
}
