/*
 * clockrate — measure an ALSA capture device's sample clock against the host.
 *
 * Captures for <seconds>, and after every read takes the stream position
 * (frames read + avail) with the timestamp ALSA takes with it
 * (snd_pcm_status, CLOCK_MONOTONIC_RAW), then fits position against time by
 * least squares. Prints the rate and its offset from nominal in ppm, with the
 * fit's residual. Two devices measured at once share the host's clock error,
 * so their difference is the difference of their own clocks.
 *
 * Build:  gcc -O2 -o clockrate tools/bench/clockrate.c -lasound
 * Run:    ./clockrate hw:CARD=C8PreX,0 30 [48000]
 * The device must be free (PipeWire profile off). Opens it at its minimum
 * channel count and first supported format; the samples are discarded.
 */
#include <alsa/asoundlib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define MAX_POINTS 200000

static double t_s[MAX_POINTS], pos[MAX_POINTS];

static void die(const char *what, int err)
{
	fprintf(stderr, "%s: %s\n", what, snd_strerror(err));
	exit(1);
}

int main(int argc, char **argv)
{
	snd_pcm_t *pcm;
	snd_pcm_hw_params_t *hw;
	snd_pcm_sw_params_t *sw;
	snd_pcm_status_t *st;
	unsigned int rate, ch;
	snd_pcm_uframes_t period = 512, buffer;
	snd_pcm_format_t fmt;
	double secs, t0 = -1;
	long long total = 0;
	int n = 0, err;
	char *buf;

	if (argc < 3) {
		fprintf(stderr, "usage: %s <device> <seconds> [rate]\n", argv[0]);
		return 1;
	}
	secs = atof(argv[2]);
	rate = argc > 3 ? atoi(argv[3]) : 48000;

	err = snd_pcm_open(&pcm, argv[1], SND_PCM_STREAM_CAPTURE, 0);
	if (err < 0)
		die("open", err);
	snd_pcm_hw_params_alloca(&hw);
	snd_pcm_hw_params_any(pcm, hw);
	snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED);
	snd_pcm_hw_params_set_format_first(pcm, hw, &fmt);
	snd_pcm_hw_params_set_channels_first(pcm, hw, &ch);
	err = snd_pcm_hw_params_set_rate(pcm, hw, rate, 0);
	if (err < 0)
		die("rate", err);
	snd_pcm_hw_params_set_period_size_near(pcm, hw, &period, NULL);
	buffer = period * 4;
	snd_pcm_hw_params_set_buffer_size_near(pcm, hw, &buffer);
	err = snd_pcm_hw_params(pcm, hw);
	if (err < 0)
		die("hw_params", err);

	snd_pcm_sw_params_alloca(&sw);
	snd_pcm_sw_params_current(pcm, sw);
	snd_pcm_sw_params_set_tstamp_mode(pcm, sw, SND_PCM_TSTAMP_ENABLE);
	snd_pcm_sw_params_set_tstamp_type(pcm, sw, SND_PCM_TSTAMP_TYPE_MONOTONIC_RAW);
	err = snd_pcm_sw_params(pcm, sw);
	if (err < 0)
		die("sw_params", err);

	buf = malloc(period * snd_pcm_frames_to_bytes(pcm, 1));
	snd_pcm_status_alloca(&st);
	snd_pcm_start(pcm);

	for (;;) {
		snd_pcm_sframes_t r = snd_pcm_readi(pcm, buf, period);
		snd_htimestamp_t ts;
		double t;

		if (r < 0) {
			fprintf(stderr, "read: %s (after %lld frames)\n",
				snd_strerror(r), total);
			return 1;
		}
		total += r;
		if (snd_pcm_status(pcm, st) < 0)
			continue;
		snd_pcm_status_get_htstamp(st, &ts);
		t = ts.tv_sec + ts.tv_nsec * 1e-9;
		if (t0 < 0)
			t0 = t;
		if (n < MAX_POINTS) {
			t_s[n] = t - t0;
			pos[n] = total + snd_pcm_status_get_avail(st);
			n++;
		}
		if (t - t0 >= secs)
			break;
	}
	snd_pcm_close(pcm);

	/* least squares: pos = a + b t */
	double st_ = 0, sp = 0, stt = 0, stp = 0, b, a, res = 0;

	for (int i = 0; i < n; i++) {
		st_ += t_s[i];
		sp += pos[i];
		stt += t_s[i] * t_s[i];
		stp += t_s[i] * pos[i];
	}
	b = (n * stp - st_ * sp) / (n * stt - st_ * st_);
	a = (sp - b * st_) / n;
	for (int i = 0; i < n; i++) {
		double e = pos[i] - (a + b * t_s[i]);

		res += e * e;
	}
	printf("%s: %d ch %s, %d points over %.1f s: rate %.4f Hz, %+.2f ppm, residual %.2f frames rms\n",
	       argv[1], ch, snd_pcm_format_name(fmt), n, t_s[n - 1], b,
	       (b / rate - 1) * 1e6, sqrt(res / n));
	return 0;
}
