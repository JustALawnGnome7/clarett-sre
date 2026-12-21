// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * fcp_mux_write — write routing tables to the device from a table file, read them back, and
 * optionally save them to flash.
 *
 * The table file is the format tools/fcp_mux_dump prints (`band <n> size <s>`, then
 * `<band> <index> 0x<entry>`; `info` lines are ignored), so a dump taken before a write is also
 * the backup that undoes it. tools/arm_mux_table.py makes one from the vendor bring-up tables.
 *
 * Without --write it only reads the device and reports, per band, how many entries differ from
 * the file. With --write it sends MUX_WRITE (0x003002, {u16 0, u16 band, u32 entries[]}) for
 * every band in the file, then reads each band back and compares. With --save as well, it then
 * sends DATA_CMD{5}, the flash save Focusrite's software and fcp-server use on the Clarett and
 * Red (so the tables survive a power cycle); without it they last until the unit powers off.
 * A band whose size differs from what MUX_INFO reports is refused, and nothing is written.
 *
 * Build:  gcc -O2 -o fcp_mux_write tools/fcp_mux_write.c
 * Run:    sudo ./fcp_mux_write /dev/snd/hwC3D0 table.txt [--write [--save]]
 *         (stop fcp-server first: the hwdep is exclusive)
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <linux/types.h>

struct fcp_cmd {
	__u32 opcode;
	__u16 req_size;
	__u16 resp_size;
	__u8  data[];
} __attribute__((packed));
#define FCP_IOCTL_CMD _IOWR('S', 0x65, struct fcp_cmd)

#define MUX_INFO  0x003000
#define MUX_READ  0x003001
#define MUX_WRITE 0x003002
#define DATA_CMD  0x800002
#define SAVE      5
#define CHUNK     28
#define BANDS     3
#define MAX_ENTRIES 255		/* MUX_READ's offset is one byte */
#define MAX_PAYLOAD 1024	/* the mailbox's payload limit */

static int fcp(int fd, __u32 op, const void *req, int req_len, void *resp, int resp_len)
{
	int buf = req_len > resp_len ? req_len : resp_len;
	struct fcp_cmd *cmd = calloc(1, sizeof(*cmd) + buf);
	int err = 0;

	if (!cmd)
		return -ENOMEM;
	cmd->opcode = op;
	cmd->req_size = req_len;
	cmd->resp_size = resp_len;
	if (req_len)
		memcpy(cmd->data, req, req_len);
	if (ioctl(fd, FCP_IOCTL_CMD, cmd) < 0)
		err = -errno;
	else if (resp_len)
		memcpy(resp, cmd->data, resp_len);
	free(cmd);
	return err;
}

static void put32(__u8 *p, __u32 v)
{
	p[0] = v;
	p[1] = v >> 8;
	p[2] = v >> 16;
	p[3] = v >> 24;
}

static __u32 get32(const __u8 *p)
{
	return p[0] | p[1] << 8 | p[2] << 16 | (__u32)p[3] << 24;
}

static int read_band(int fd, int band, int size, __u32 *out)
{
	__u8 win[CHUNK * 4];
	int i, k, err;

	for (i = 0; i < size; i += CHUNK) {
		int n = size - i < CHUNK ? size - i : CHUNK;
		__u8 req[4] = { i, 0, n, band };

		err = fcp(fd, MUX_READ, req, sizeof(req), win, n * 4);
		if (err)
			return err;
		for (k = 0; k < n; k++)
			out[i + k] = get32(win + 4 * k);
	}
	return 0;
}

static int count_diff(const __u32 *a, const __u32 *b, int n)
{
	int i, d = 0;

	for (i = 0; i < n; i++)
		d += a[i] != b[i];
	return d;
}

int main(int argc, char **argv)
{
	static __u32 file[BANDS][MAX_ENTRIES], dev[BANDS][MAX_ENTRIES];
	int fsize[BANDS] = { -1, -1, -1 }, dsize[BANDS];
	int do_write = 0, do_save = 0, fd, b, i, err, bad = 0;
	char line[256];
	__u8 info[12];
	FILE *f;

	if (argc < 3 || argc > 5)
		goto usage;
	for (i = 3; i < argc; i++) {
		if (!strcmp(argv[i], "--write"))
			do_write = 1;
		else if (!strcmp(argv[i], "--save"))
			do_save = 1;
		else
			goto usage;
	}
	if (do_save && !do_write)
		goto usage;

	f = fopen(argv[2], "r");
	if (!f) {
		fprintf(stderr, "open %s: %s\n", argv[2], strerror(errno));
		return 1;
	}
	while (fgets(line, sizeof(line), f)) {
		int band, idx, size;
		unsigned int val;

		if (sscanf(line, "band %d size %d", &band, &size) == 2) {
			if (band < 0 || band >= BANDS || size < 1 || size > MAX_ENTRIES) {
				fprintf(stderr, "bad line: %s", line);
				return 1;
			}
			fsize[band] = size;
		} else if (sscanf(line, "%d %d 0x%x", &band, &idx, &val) == 3) {
			if (band < 0 || band >= BANDS || fsize[band] < 0 ||
			    idx < 0 || idx >= fsize[band]) {
				fprintf(stderr, "bad line: %s", line);
				return 1;
			}
			file[band][idx] = val;
		}
	}
	fclose(f);

	fd = open(argv[1], O_RDWR);
	if (fd < 0) {
		fprintf(stderr, "open %s: %s (fcp-server still running?)\n", argv[1],
			strerror(errno));
		return 1;
	}
	err = fcp(fd, MUX_INFO, NULL, 0, info, sizeof(info));
	if (err) {
		fprintf(stderr, "MUX_INFO: %s\n", strerror(-err));
		return 1;
	}
	for (b = 0; b < BANDS; b++) {
		dsize[b] = info[2 * b] | info[2 * b + 1] << 8;
		if (fsize[b] < 0)
			continue;
		if (fsize[b] != dsize[b] || 4 + 4 * fsize[b] > MAX_PAYLOAD) {
			fprintf(stderr, "band %d: file has %d entries, device %d%s\n", b,
				fsize[b], dsize[b],
				4 + 4 * fsize[b] > MAX_PAYLOAD ? " (past the payload limit)" : "");
			bad = 1;
		}
	}
	if (bad) {
		fprintf(stderr, "nothing written\n");
		return 1;
	}

	for (b = 0; b < BANDS; b++) {
		if (fsize[b] < 0)
			continue;
		err = read_band(fd, b, dsize[b], dev[b]);
		if (err) {
			fprintf(stderr, "MUX_READ band %d: %s\n", b, strerror(-err));
			return 1;
		}
		printf("band %d: %d entries, %d differ from the file\n", b, fsize[b],
		       count_diff(file[b], dev[b], fsize[b]));
	}
	if (!do_write) {
		printf("read only (--write to write the file's bands)\n");
		return 0;
	}

	for (b = 0; b < BANDS; b++) {
		int len = 4 + 4 * fsize[b];
		__u8 req[MAX_PAYLOAD] = { 0 };

		if (fsize[b] < 0)
			continue;
		req[2] = b;
		req[3] = b >> 8;
		for (i = 0; i < fsize[b]; i++)
			put32(req + 4 + 4 * i, file[b][i]);
		err = fcp(fd, MUX_WRITE, req, len, NULL, 0);
		if (err) {
			fprintf(stderr, "MUX_WRITE band %d: %s (bands before it are written)\n",
				b, strerror(-err));
			return 1;
		}
		err = read_band(fd, b, dsize[b], dev[b]);
		if (err) {
			fprintf(stderr, "read-back band %d: %s\n", b, strerror(-err));
			return 1;
		}
		i = count_diff(file[b], dev[b], fsize[b]);
		printf("band %d: written, read back %s\n", b, i ? "DIFFERENT" : "identical");
		if (i) {
			fprintf(stderr, "band %d: %d entries differ after the write; not saving\n",
				b, i);
			return 1;
		}
	}
	if (do_save) {
		__u8 req[4];

		put32(req, SAVE);
		err = fcp(fd, DATA_CMD, req, sizeof(req), NULL, 0);
		if (err) {
			fprintf(stderr, "flash save: %s\n", strerror(-err));
			return 1;
		}
		printf("saved to flash\n");
	} else {
		printf("not saved: the tables last until the unit powers off (--save to keep them)\n");
	}
	close(fd);
	return 0;

usage:
	fprintf(stderr, "usage: %s /dev/snd/hwC<n>D0 <table file> [--write [--save]]\n", argv[0]);
	return 2;
}
