// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * fcp_mux_dump — print the device's routing tables as the device holds them, read-only:
 * MUX_INFO (0x003000) for the band sizes, then MUX_READ (0x003001) in 28-entry windows, exactly as
 * fcp-server reads them. Nothing is written to the device.
 *
 * Why: fcp-server writes every routing change into all three rate tables (single, double and quad
 * speed), but only ever reads the single-speed one back. What actually landed in the double/quad
 * tables -- where S/MUX renumbers a second ADAT port -- is visible only by reading them directly.
 * And another program (Focusrite's own) may have written tables our maps do not expect.
 *
 * Each entry is (src_pin << 12) | dst_pin.
 *
 *   fcp_mux_dump DEV                     every band, as a table file for tools/mux_compare.py and
 *                                        tools/fcp_mux_write (so it is also a backup):
 *                                          info <the six u16 words of the MUX_INFO reply>
 *                                          band <n> size <entries>
 *                                          <band> <index> 0x<entry>
 *   fcp_mux_dump DEV BAND [DST_PIN...]   one band (0/1/2 = single/double/quad), readable; with
 *                                        destination pins (hex), only those entries
 *
 * The hwdep zeroes the reply buffer first, so an entry the device did not send reads 0.
 *
 * Build:  gcc -O2 -o fcp_mux_dump tools/fcp_mux_dump.c
 * Run:    sudo ./fcp_mux_dump /dev/snd/hwC3D0 > mux.txt
 *         sudo ./fcp_mux_dump /dev/snd/hwC3D0 1 0x204 0x613     (band 1 = double speed)
 * Stop fcp-server first: the hwdep is exclusive.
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

#define MUX_INFO 0x003000
#define MUX_READ 0x003001
#define CHUNK    28
#define MAX_ENTRIES 255		/* the request's offset is one byte */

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

static __u32 le32(const __u8 *p)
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
		if (err) {
			fprintf(stderr, "MUX_READ band %d offset %d: %s\n", band, i,
				strerror(-err));
			return err;
		}
		for (k = 0; k < n; k++)
			out[i + k] = le32(win + 4 * k);
	}
	return 0;
}

int main(int argc, char **argv)
{
	static __u32 tab[MAX_ENTRIES];
	__u8 info[12];
	int fd, band, i, j, err, size[3], one = -1;

	if (argc < 2) {
		fprintf(stderr, "usage: %s DEV [BAND [DST_PIN...]]   (BAND 0/1/2 = single/double/quad)\n",
			argv[0]);
		return 2;
	}
	if (argc >= 3) {
		one = atoi(argv[2]);
		if (one < 0 || one > 2) {
			fprintf(stderr, "band must be 0, 1 or 2\n");
			return 2;
		}
	}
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
	for (band = 0; band < 3; band++) {
		size[band] = info[2 * band] | info[2 * band + 1] << 8;
		if (size[band] > MAX_ENTRIES) {
			fprintf(stderr, "band %d: size %d is past what MUX_READ can address\n",
				band, size[band]);
			size[band] = MAX_ENTRIES;
		}
	}

	if (one >= 0) {
		if (read_band(fd, one, size[one], tab))
			return 1;
		printf("band %d: %d entries (sizes %d/%d/%d)\n", one, size[one], size[0], size[1],
		       size[2]);
		for (i = 0; i < size[one]; i++) {
			unsigned int dst = tab[i] & 0xfff, src = (tab[i] >> 12) & 0xfff;
			int show = argc == 3;

			for (j = 3; j < argc; j++)
				if (strtoul(argv[j], NULL, 0) == dst)
					show = 1;
			if (show)
				printf("  slot %3d: dst 0x%03x <- src 0x%03x\n", i, dst, src);
		}
		close(fd);
		return 0;
	}

	printf("info");
	for (i = 0; i < 6; i++)
		printf(" %u", info[2 * i] | info[2 * i + 1] << 8);
	printf("\n");
	for (band = 0; band < 3; band++) {
		if (read_band(fd, band, size[band], tab))
			return 1;
		printf("band %d size %d\n", band, size[band]);
		for (i = 0; i < size[band]; i++)
			printf("%d %d 0x%08x\n", band, i, tab[i]);
	}
	close(fd);
	return 0;
}
