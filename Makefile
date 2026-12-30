PKGS = gtk4 json-glib-1.0
CFLAGS = -std=c17 -O2 -Wall -Wextra -Werror $(shell pkg-config --cflags $(PKGS))
LDLIBS = $(shell pkg-config --libs $(PKGS)) -lm

all: live-music

live-music: gui.c engine.c engine.h
	$(CC) $(CFLAGS) -o $@ gui.c engine.c $(LDLIBS)

test_engine: test_engine.c engine.c engine.h
	$(CC) $(CFLAGS) -o $@ test_engine.c engine.c $(LDLIBS)

test: test_engine
	./test_engine tests/dump.json

clean:
	rm -f live-music test_engine

.PHONY: all test clean
