# SPDX-License-Identifier: GPL-3.0-or-later
# Mars T41 NNA object detector (mars-detect)

CC ?= gcc
STRIP ?= strip
CFLAGS ?= -O3 -funroll-loops -fno-strict-aliasing
override CFLAGS += -Wall -Wno-unused-function -Wno-unused-variable -Iinclude -Icore -Imars
override LDFLAGS += -lpthread -lm

SRCS := \
	core/device.c \
	core/memory.c \
	core/tensor.c \
	core/nna_dma.c \
	core/aip.c \
	mars/mars_runtime.c \
	mars/mxu_conv.c \
	mars/mxu_ops.c \
	mars/mars_detect.c

TARGET := mars-detect

all: $(TARGET)

$(TARGET): $(SRCS)
	$(CC) $(CFLAGS) $(SRCS) $(LDFLAGS) -o $@

clean:
	rm -f $(TARGET) *.o

.PHONY: all clean
