/**
 *    Name:        port_main.c
 *    Description: the Mega Drive port frontend: a game's readable C natively, with SDL3 (window, sound, keyboard,
 *                 gamepads) around the board of md_machine.h
 *
 *    Usage: <game> [ROM] [--frames N] [--screenshot FRAME file.bmp] [--input script.txt] [--hashes file.txt
 *                  [--blank LOW HIGH]...] [--fast]
 *    The ROM: the argument, else the config's rom, else PortGame.rom_name next to the program. --frames quits after
 *    N frames, --screenshot saves the picture after FRAME frames (checks without a person, e.g. with
 *    SDL_VIDEO_DRIVER=dummy SDL_AUDIO_DRIVER=dummy). --input replays the pads from a script (genref's: lines
 *    "FRAME BUTTONS [BUTTONS2]", letters among U D L R B C A S, '-' for none), --hashes writes genref's hashes of
 *    each frame (genref --hashes, --blank as there): the port itself checked against the reference, frame by frame.
 *    --fast runs without the pace (and without sound).
 *    The game runs on a thread of its own, from its reset (its C never returns). At the end of each frame
 *    (MachineHost.frame_done, the vertical blank's start) it hands the picture and the sound over and waits; the
 *    main thread shows them, takes the pads, and lets the next frame run. Quitting leaves the game's thread waiting
 *    there: the program ends around it (the board is C++, nothing is jumped out of).
 *    The pace is the sound's (59.92 frames a second, NTSC: the sound queue is kept 'latency_frames' deep), or a timer
 *    when sound is off. The config: <short_name>.ini next to the program, written with the defaults the first time.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <SDL3/SDL.h>
#include <SDL3/SDL_main.h>

#include "mdsound.h"
#include "port.h"
#include "rt68000.h"

/* the game's C (decompile_genesis.py), its translated instructions (translate_68000.py) and its leaders (built in) */
extern const md_code_entry game_code[];
extern const size_t game_code_count;
extern void game_entry(void);
extern void game_prepare(void);
extern const rt_entry *const rt_tables[];
extern const int rt_table_count;
extern const rt_ram_entry rt_ram_code[];
extern const uint32_t game_leaders[];
extern const size_t game_leader_count;
#ifdef PORT_Z80
extern const ms_c_program z80_c_program;    /* the Z80's program as C (decompile_z80.py), where the game has it */
extern const char z80_timing_text[];        /* and its timing model (tools/port/text_c.py) */
#endif

#define MASTER_CLOCK 53693175.0     /* NTSC */
#define FRAME_CLOCKS (3420.0 * 262) /* a line of 3420 master clocks, 262 lines */
#define MAX_SAMPLES 4096            /* a frame's sound: about 888 stereo pairs at the YM2612's rate */
#define MAX_BLANKS 8

typedef struct Shared
{
	SDL_Semaphore *ready, *go;
	uint32_t pixels[MACHINE_WIDTH * MACHINE_HEIGHT];
	int width;                  /* of the picture's lines: 320 or 256 */
	int16_t sound[MAX_SAMPLES * 2];
	size_t values;              /* the frame's sound: left and right, one after the other */
	uint8_t buttons[2];
	bool hashing;
	long blank_low[MAX_BLANKS], blank_high[MAX_BLANKS];
	int blanks;
	uint64_t hashes[MACHINE_HASHES];
	const char *stopped;        /* why the game stopped, or NULL */
	uint32_t stopped_at;
} Shared;

static Shared shared;

static void frame_done(void *user)
{
	Shared *s = user;
	if (s->hashing)
		machine_hashes(s->hashes, s->blank_low, s->blank_high, s->blanks);
	memcpy(s->pixels, machine_picture(), sizeof(s->pixels));
	s->width = machine_picture_width();
	size_t count;
	const int16_t *mix = ms_frame_mix(&count);
	s->values = SDL_min(count, (size_t)MAX_SAMPLES * 2);
	memcpy(s->sound, mix, s->values * sizeof(int16_t));
	SDL_SignalSemaphore(s->ready);
	SDL_WaitSemaphore(s->go);
	machine_set_buttons(1, s->buttons[0]);
	machine_set_buttons(2, s->buttons[1]);
}

static void stopped(void *user, const char *why, uint32_t address)
{
	Shared *s = user;
	s->stopped = why;
	s->stopped_at = address;
	SDL_SignalSemaphore(s->ready);
	for (;;)
		SDL_WaitSemaphore(s->go);   /* (never to go on: the program ends around this thread) */
}

static int game_thread(void *user)
{
	(void)user;
	machine_ram_code(rt_ram_code);
	machine_run_readable(game_code, game_code_count, game_entry, game_prepare, rt_tables, rt_table_count);
	return 0;
}

/* the ROM, when it is the game's: NULL and a message otherwise */
static uint8_t *load_rom(const char *path, size_t *size, char *why, size_t why_size)
{
	uint8_t *data = SDL_LoadFile(path, size);
	if (!data)
	{
		SDL_snprintf(why, why_size, "Cannot read the ROM %s.\nPut your own dump of the game there, or name it in "
			"%s.ini ([General] rom = ...).", path, port_game.short_name);
		return NULL;
	}
	const uint16_t checksum = *size > 0x18F ? (uint16_t)(data[0x18E] << 8 | data[0x18F]) : 0;
	if (*size != port_game.rom_size || checksum != port_game.checksum)
	{
		SDL_snprintf(why, why_size, "%s is not %s (%zu bytes, header checksum %04X expected).", path, port_game.title,
			port_game.rom_size, port_game.checksum);
		SDL_free(data);
		return NULL;
	}
	return data;
}

typedef struct
{
	long frame;
	uint8_t pads[2];
} Press;

static uint8_t pad_of(const char *text)
{
	uint8_t mask = 0;
	for (const char *c = text; *c && *c != '-'; c++)
	{
		const char *at = strchr("UDLRBCAS", *c);
		if (at)
			mask |= (uint8_t)(1 << (at - "UDLRBCAS"));
	}
	return mask;
}

/* genref's input script: NULL if it cannot be read */
static Press *read_script(const char *path, int *count)
{
	FILE *file = fopen(path, "r");
	if (!file)
		return NULL;
	int capacity = 64;
	Press *presses = SDL_malloc(capacity * sizeof(Press));
	*count = 0;
	char line[256];
	while (fgets(line, sizeof(line), file))
	{
		char *hash = strchr(line, '#');
		if (hash)
			*hash = 0;
		long frame;
		char first[64], second[64] = "-";
		if (sscanf(line, "%ld %63s %63s", &frame, first, second) < 2)
			continue;
		if (*count == capacity)
			presses = SDL_realloc(presses, (capacity *= 2) * sizeof(Press));
		presses[(*count)++] = (Press){ frame, { pad_of(first), pad_of(second) } };
	}
	fclose(file);
	return presses;
}

/* what the script holds in frame 'frame' */
static void script_pads(const Press *presses, int count, long frame, uint8_t pads[2])
{
	pads[0] = pads[1] = 0;
	for (int i = 0; i < count && presses[i].frame <= frame; i++)
	{
		pads[0] = presses[i].pads[0];
		pads[1] = presses[i].pads[1];
	}
}

/* the pad from the keyboard and every gamepad open */
static uint8_t read_pad(const PortConfig *config, SDL_Gamepad **pads, int pad_count)
{
	uint8_t buttons = 0;
	const bool *keys = SDL_GetKeyboardState(NULL);
	for (int button = 0; button < PORT_BUTTONS; button++)
		if (keys[config->keys[button]])
			buttons |= (uint8_t)(1 << button);
	if (!config->gamepad)
		return buttons;
	for (int i = 0; i < pad_count; i++)
	{
		SDL_Gamepad *pad = pads[i];
		if (!pad)
			continue;
		/* the face buttons by place: a Mega Drive pad's row A B C, left to right */
		static const struct { SDL_GamepadButton pad; uint8_t button; } map[] = {
			{ SDL_GAMEPAD_BUTTON_WEST, MACHINE_A }, { SDL_GAMEPAD_BUTTON_SOUTH, MACHINE_B },
			{ SDL_GAMEPAD_BUTTON_EAST, MACHINE_C }, { SDL_GAMEPAD_BUTTON_NORTH, MACHINE_A },
			{ SDL_GAMEPAD_BUTTON_LEFT_SHOULDER, MACHINE_A }, { SDL_GAMEPAD_BUTTON_RIGHT_SHOULDER, MACHINE_C },
			{ SDL_GAMEPAD_BUTTON_DPAD_UP, MACHINE_UP }, { SDL_GAMEPAD_BUTTON_DPAD_DOWN, MACHINE_DOWN },
			{ SDL_GAMEPAD_BUTTON_DPAD_LEFT, MACHINE_LEFT }, { SDL_GAMEPAD_BUTTON_DPAD_RIGHT, MACHINE_RIGHT },
			{ SDL_GAMEPAD_BUTTON_START, MACHINE_START }, { SDL_GAMEPAD_BUTTON_BACK, MACHINE_START },
		};
		for (size_t k = 0; k < SDL_arraysize(map); k++)
			if (SDL_GetGamepadButton(pad, map[k].pad))
				buttons |= map[k].button;
		const int x = SDL_GetGamepadAxis(pad, SDL_GAMEPAD_AXIS_LEFTX), y = SDL_GetGamepadAxis(pad, SDL_GAMEPAD_AXIS_LEFTY);
		if (x < -config->deadzone)
			buttons |= MACHINE_LEFT;
		if (x > config->deadzone)
			buttons |= MACHINE_RIGHT;
		if (y < -config->deadzone)
			buttons |= MACHINE_UP;
		if (y > config->deadzone)
			buttons |= MACHINE_DOWN;
	}
	/* (a pad cannot press both ways at once: the game may not expect it) */
	if ((buttons & MACHINE_LEFT) && (buttons & MACHINE_RIGHT))
		buttons &= (uint8_t)~(MACHINE_LEFT | MACHINE_RIGHT);
	if ((buttons & MACHINE_UP) && (buttons & MACHINE_DOWN))
		buttons &= (uint8_t)~(MACHINE_UP | MACHINE_DOWN);
	return buttons;
}

/* where the picture goes in the window: as large as fits, at the aspect asked for */
static SDL_FRect picture_place(SDL_Renderer *renderer, bool aspect_4_3, int width)
{
	int out_width, out_height;
	SDL_GetCurrentRenderOutputSize(renderer, &out_width, &out_height);
	const float aspect = aspect_4_3 ? 4.0f / 3.0f : (float)width / MACHINE_HEIGHT;
	float w = (float)out_width, h = w / aspect;
	if (h > (float)out_height)
	{
		h = (float)out_height;
		w = h * aspect;
	}
	return (SDL_FRect){ ((float)out_width - w) / 2, ((float)out_height - h) / 2, w, h };
}

static int fail(const char *message)
{
	fprintf(stderr, "%s\n", message);
	SDL_Quit();
	return 1;
}

int main(int argc, char **argv)
{
	if (!SDL_Init(SDL_INIT_VIDEO | SDL_INIT_AUDIO | SDL_INIT_GAMEPAD))
	{
		fprintf(stderr, "SDL: %s\n", SDL_GetError());
		return 1;
	}
	const char *base = SDL_GetBasePath();
	char ini_path[1200], rom_path[1200];
	SDL_snprintf(ini_path, sizeof(ini_path), "%s%s.ini", base ? base : "", port_game.short_name);
	PortConfig config;
	port_config_defaults(&config);
	if (!port_config_load(&config, ini_path))
		port_config_save(&config, ini_path);
	const char *rom_argument = NULL, *screenshot_path = NULL, *script_path = NULL, *hashes_path = NULL;
	long frame_limit = -1, screenshot_frame = -1;
	bool fast = false;
	for (int i = 1; i < argc; i++)
	{
		if (!strcmp(argv[i], "--frames") && i + 1 < argc)
			frame_limit = strtol(argv[++i], NULL, 0);
		else if (!strcmp(argv[i], "--screenshot") && i + 2 < argc)
		{
			screenshot_frame = strtol(argv[++i], NULL, 0);
			screenshot_path = argv[++i];
		}
		else if (!strcmp(argv[i], "--input") && i + 1 < argc)
			script_path = argv[++i];
		else if (!strcmp(argv[i], "--hashes") && i + 1 < argc)
			hashes_path = argv[++i];
		else if (!strcmp(argv[i], "--blank") && i + 2 < argc && shared.blanks < MAX_BLANKS)
		{
			shared.blank_low[shared.blanks] = strtol(argv[++i], NULL, 16);
			shared.blank_high[shared.blanks++] = strtol(argv[++i], NULL, 16);
		}
		else if (!strcmp(argv[i], "--fast"))
			fast = true;
		else if (argv[i][0] != '-' && !rom_argument)
			rom_argument = argv[i];
		else
		{
			fprintf(stderr, "Usage: %s [ROM] [--frames N] [--screenshot FRAME file.bmp] [--input script.txt] "
				"[--hashes file.txt [--blank LOW HIGH]...] [--fast]\n", argv[0]);
			SDL_Quit();
			return 1;
		}
	}
	if (rom_argument)
		SDL_strlcpy(rom_path, rom_argument, sizeof(rom_path));
	else if (config.rom[0])
		SDL_strlcpy(rom_path, config.rom, sizeof(rom_path));
	else
		SDL_snprintf(rom_path, sizeof(rom_path), "%s%s", base ? base : "", port_game.rom_name);

	char why[1600];
	size_t rom_size;
	uint8_t *rom = load_rom(rom_path, &rom_size, why, sizeof(why));
	if (!rom || !machine_load(rom, rom_size))
	{
		if (rom)
			SDL_snprintf(why, sizeof(why), "The board does not take %s.", rom_path);
		SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, port_game.title, why, NULL);
		return fail(why);
	}
	SDL_free(rom);
	machine_set_leaders(game_leaders, game_leader_count);
#ifdef PORT_Z80
	ms_use_timing_text(z80_timing_text);
	ms_use_c(&z80_c_program, 1);
#endif
	int press_count = 0;
	Press *presses = NULL;
	if (script_path && !(presses = read_script(script_path, &press_count)))
		return fail("Cannot read the input script");
	FILE *hashes_file = NULL;
	if (hashes_path && !(hashes_file = fopen(hashes_path, "w")))
		return fail("Cannot write the hashes");
	shared.hashing = hashes_file != NULL;

	SDL_Window *window = SDL_CreateWindow(port_game.title, MACHINE_WIDTH * config.scale, MACHINE_HEIGHT * config.scale,
		SDL_WINDOW_RESIZABLE | (config.fullscreen ? SDL_WINDOW_FULLSCREEN : 0));
	SDL_Renderer *renderer = window ? SDL_CreateRenderer(window, NULL) : NULL;
	SDL_Texture *texture = renderer ? SDL_CreateTexture(renderer, SDL_PIXELFORMAT_XRGB8888,
		SDL_TEXTUREACCESS_STREAMING, MACHINE_WIDTH, MACHINE_HEIGHT) : NULL;
	if (!texture)
		return fail(SDL_GetError());
	SDL_SetRenderVSync(renderer, config.vsync && !fast ? 1 : 0);
	SDL_SetTextureScaleMode(texture, config.linear ? SDL_SCALEMODE_LINEAR : SDL_SCALEMODE_NEAREST);
	SDL_HideCursor();

	/* the sound at the YM2612's rate (about 53267 Hz): SDL converts it to the device's */
	SDL_AudioStream *audio = NULL;
	const double frame_seconds = FRAME_CLOCKS / MASTER_CLOCK;
	const double values_per_frame = 2.0 * ms_mix_rate() * frame_seconds;
	if (config.sound && !fast)
	{
		const SDL_AudioSpec spec = { SDL_AUDIO_S16, 2, (int)ms_mix_rate() };
		audio = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, NULL, NULL);
		if (audio)
			SDL_ResumeAudioStreamDevice(audio);
		else
			SDL_Log("no sound: %s", SDL_GetError());
	}

	SDL_Gamepad *pads[8] = { 0 };
	int pad_count = 0;

	shared.ready = SDL_CreateSemaphore(0);
	shared.go = SDL_CreateSemaphore(0);
	const MachineHost host = { frame_done, NULL, stopped, NULL, &shared };
	machine_set_host(&host);
	if (presses)
		script_pads(presses, press_count, 0, shared.buttons);
	else
		shared.buttons[0] = read_pad(&config, pads, pad_count);
	machine_set_buttons(1, shared.buttons[0]);
	machine_set_buttons(2, shared.buttons[1]);
	/* (the game's C nests deep: a large stack) */
	const SDL_PropertiesID thread_properties = SDL_CreateProperties();
	SDL_SetPointerProperty(thread_properties, SDL_PROP_THREAD_CREATE_ENTRY_FUNCTION_POINTER, (void *)game_thread);
	SDL_SetStringProperty(thread_properties, SDL_PROP_THREAD_CREATE_NAME_STRING, "game");
	SDL_SetNumberProperty(thread_properties, SDL_PROP_THREAD_CREATE_STACKSIZE_NUMBER, 64 * 1024 * 1024);
	SDL_Thread *thread = SDL_CreateThreadWithProperties(thread_properties);
	SDL_DestroyProperties(thread_properties);
	SDL_DetachThread(thread);   /* (it never returns: the program ends around it) */

	const Uint64 frame_ns = (Uint64)(frame_seconds * 1e9);
	Uint64 next = SDL_GetTicksNS();
	long frame = 0;
	int status = 0;
	bool running = true;
	while (running)
	{
		SDL_Event event;
		while (SDL_PollEvent(&event))
		{
			if (event.type == SDL_EVENT_QUIT)
				running = false;
			else if (event.type == SDL_EVENT_KEY_DOWN && !event.key.repeat)
			{
				if ((int)event.key.scancode == config.quit_key)
					running = false;
				else if ((int)event.key.scancode == config.fullscreen_key
					|| (event.key.scancode == SDL_SCANCODE_RETURN && (event.key.mod & SDL_KMOD_ALT)))
				{
					config.fullscreen = !config.fullscreen;
					SDL_SetWindowFullscreen(window, config.fullscreen);
				}
			}
			else if (event.type == SDL_EVENT_GAMEPAD_ADDED && pad_count < (int)SDL_arraysize(pads))
				pads[pad_count++] = SDL_OpenGamepad(event.gdevice.which);
			else if (event.type == SDL_EVENT_GAMEPAD_REMOVED)
				for (int i = 0; i < pad_count; i++)
					if (pads[i] && SDL_GetGamepadID(pads[i]) == event.gdevice.which)
					{
						SDL_CloseGamepad(pads[i]);
						pads[i] = NULL;
					}
		}
		if (!running)
			break;

		SDL_WaitSemaphore(shared.ready);            /* the frame the game just ran */
		if (shared.stopped)
		{
			SDL_snprintf(why, sizeof(why), "The game stopped: %s at %06X.", shared.stopped, shared.stopped_at);
			if (!fast)
				SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, port_game.title, why, window);
			fprintf(stderr, "frame %ld: %s\n", frame, why);
			status = 2;
			break;
		}
		const int width = shared.width;
		SDL_UpdateTexture(texture, NULL, shared.pixels, MACHINE_WIDTH * 4);
		if (hashes_file)
		{
			fprintf(hashes_file, "%ld", frame);
			for (int i = 0; i < MACHINE_HASHES; i++)
				fprintf(hashes_file, " %016llx", (unsigned long long)shared.hashes[i]);
			fputc('\n', hashes_file);
		}
		frame++;
		if (frame == screenshot_frame)
		{
			SDL_Surface *picture = SDL_CreateSurfaceFrom(width, MACHINE_HEIGHT, SDL_PIXELFORMAT_XRGB8888,
				shared.pixels, MACHINE_WIDTH * 4);
			if (!picture || !SDL_SaveBMP(picture, screenshot_path))
				SDL_Log("cannot save %s: %s", screenshot_path, SDL_GetError());
			SDL_DestroySurface(picture);
		}
		if (frame == frame_limit)
			running = false;
		if (audio)
			SDL_PutAudioStreamData(audio, shared.sound, (int)(shared.values * sizeof(int16_t)));

		/* the next frame's pads; it runs while this one shows */
		if (presses)
			script_pads(presses, press_count, frame, shared.buttons);
		else
			shared.buttons[0] = read_pad(&config, pads, pad_count);
		if (running)
			SDL_SignalSemaphore(shared.go);

		SDL_SetRenderDrawColor(renderer, 0, 0, 0, 255);
		SDL_RenderClear(renderer);
		const SDL_FRect source = { 0, 0, (float)width, MACHINE_HEIGHT };
		const SDL_FRect place = picture_place(renderer, config.aspect_4_3, width);
		SDL_RenderTexture(renderer, texture, &source, &place);
		SDL_RenderPresent(renderer);

		/* the pace: the sound's queue, or the clock */
		if (fast)
			;
		else if (audio)
		{
			const int limit = (int)(values_per_frame * config.latency_frames * sizeof(int16_t));
			while (SDL_GetAudioStreamQueued(audio) > limit)
				SDL_DelayNS(500000);
		}
		else
		{
			next += frame_ns;
			const Uint64 now = SDL_GetTicksNS();
			if (next > now)
				SDL_DelayPrecise(next - now);
			else
				next = now;
		}
	}

	/* (the game's thread waits at its frame's end, or has stopped: the program ends around it) */
	if (hashes_file)
		fclose(hashes_file);
	fflush(stdout);
	SDL_free(presses);
	for (int i = 0; i < pad_count; i++)
		if (pads[i])
			SDL_CloseGamepad(pads[i]);
	SDL_DestroyAudioStream(audio);
	SDL_DestroyTexture(texture);
	SDL_DestroyRenderer(renderer);
	SDL_DestroyWindow(window);
	SDL_Quit();
	_Exit(status);
}
