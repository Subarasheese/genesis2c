/**
 *    Name:        port.h
 *    Description: what a game's port says about itself (games/<game>/port/game.c), and the frontend's config
 *
 *    The frontend (port_main.c) is the same for every Mega Drive game: it runs the game's readable C on the board of
 *    md_machine.h, on a thread of its own, and shows its frames with SDL3: a window, sound, the keyboard and
 *    gamepads (SDL3's gamepad API: XInput on Windows). A game adds only a PortGame.
 */
#ifndef PORT_H
#define PORT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "md_machine.h"

#define PORT_BUTTONS 8              /* the pad's: Up Down Left Right B C A Start, bit n of md_machine.h's masks */

typedef struct PortGame
{
	const char *title;          /* the window's title */
	const char *short_name;     /* files: <short_name>.ini */
	const char *rom_name;       /* the ROM looked for when the config names none */
	size_t rom_size;            /* its size in bytes */
	uint16_t checksum;          /* the header's checksum (the word at $18E): the right ROM */
} PortGame;

extern const PortGame port_game;   /* the game's port defines it */

typedef struct PortConfig
{
	char rom[1024];
	int scale;                  /* the window: 320x224 times scale */
	bool fullscreen;
	bool vsync;
	bool aspect_4_3;            /* the picture as a TV shows it, else square pixels */
	bool linear;                /* smooth scaling */
	bool sound;
	int latency_frames;         /* the sound queued ahead, in frames */
	int keys[PORT_BUTTONS];     /* SDL scancodes */
	bool gamepad;
	int deadzone;               /* the left stick as the D-pad, past this */
	int quit_key, fullscreen_key;
} PortConfig;

void port_config_defaults(PortConfig *config);
bool port_config_load(PortConfig *config, const char *path);    /* false: no file (the defaults stay) */
bool port_config_save(const PortConfig *config, const char *path);

#endif
