# The Mega Drive port toolkit: a game's readable C as a native program (SDL3: window, sound, keyboard, gamepads).
# A game's port/CMakeLists.txt sets GENESIS_TO_C_ROOT and calls
#
#     genesis_port(<target> C_DIR <the game's readable C> TRANSLATED_DIR <its translated instructions>
#                  LEADERS <its leaders file> GAME <its game.c, a PortGame>
#                  [Z80_DIR <its Z80 program as C> Z80_TIMING <that program's timing model>])
#
# The generated C (decompile_genesis.py --out, translate_68000.py, decompile_z80.py) is not in git: generate it
# first. The ROM is not part of the program: the player gives their own (port_main.c).
# The board is the one the frame check runs the C on (tools/core/genesis: md_machine with console-decomp's board,
# MAME's 68000, Z80 and PSG and ymfm's YM2612, all BSD-3-Clause), so the check covers what the port ships.

set(GENESIS_PORT_DIR ${CMAKE_CURRENT_LIST_DIR})
set(GENESIS_RUNTIME_DIR ${GENESIS_TO_C_ROOT}/tools/core/genesis/runtime)

find_package(SDL3 REQUIRED CONFIG)
find_package(Python3 REQUIRED COMPONENTS Interpreter)

# the board and its chips: tools/core/genesis's libraries (md_machine and what it links)
if(NOT TARGET md_machine)
	add_subdirectory(${GENESIS_TO_C_ROOT}/tools/core/genesis ${CMAKE_BINARY_DIR}/genesis_board EXCLUDE_FROM_ALL)
endif()

# the sources of a folder of readable C as the build compiles them: each NAME.c that has a timing sidecar beside it
# (NAME.timing, tools/core/genesis/reading.py) merged with it into OUT_DIR, byte for byte the C the frame check ran;
# the others as they are. A function edited since its sidecar was made stops the build (merge_timing.py)
function(genesis_port_merged sources_var source_dir out_dir)
	file(GLOB_RECURSE sidecars CONFIGURE_DEPENDS ${source_dir}/*.timing)
	set(built)
	foreach(source ${${sources_var}})
		string(REGEX REPLACE "\\.c$" ".timing" sidecar ${source})
		if(EXISTS ${sidecar})
			file(RELATIVE_PATH place ${source_dir} ${source})
			set(merged ${out_dir}/${place})
			add_custom_command(OUTPUT ${merged}
				COMMAND Python3::Interpreter ${GENESIS_PORT_DIR}/merge_timing.py ${source} ${sidecar} ${merged}
				DEPENDS ${GENESIS_PORT_DIR}/merge_timing.py ${source} ${sidecar}
				VERBATIM)
			list(APPEND built ${merged})
		else()
			list(APPEND built ${source})
		endif()
	endforeach()
	set(${sources_var} ${built} PARENT_SCOPE)
endfunction()

function(genesis_port target)
	cmake_parse_arguments(PORT "" "C_DIR;TRANSLATED_DIR;LEADERS;GAME;Z80_DIR;Z80_TIMING" "" ${ARGN})
	if(NOT EXISTS ${PORT_C_DIR}/game.h)
		message(FATAL_ERROR "${PORT_C_DIR} holds no readable C: run tools/core/genesis/decompile_genesis.py first")
	endif()
	if(NOT EXISTS ${PORT_TRANSLATED_DIR}/table.c)
		message(FATAL_ERROR "${PORT_TRANSLATED_DIR} holds no translated instructions: run translate_68000.py first")
	endif()
	file(GLOB_RECURSE game_sources CONFIGURE_DEPENDS ${PORT_C_DIR}/*.c)
	genesis_port_merged(game_sources ${PORT_C_DIR} ${CMAKE_CURRENT_BINARY_DIR}/${target}_merged)
	file(GLOB translated_sources CONFIGURE_DEPENDS ${PORT_TRANSLATED_DIR}/*.c)
	set(leaders_c ${CMAKE_CURRENT_BINARY_DIR}/${target}_leaders.c)
	add_custom_command(OUTPUT ${leaders_c}
		COMMAND Python3::Interpreter ${GENESIS_PORT_DIR}/leaders_c.py ${PORT_LEADERS} ${leaders_c}
		DEPENDS ${GENESIS_PORT_DIR}/leaders_c.py ${PORT_LEADERS}
		VERBATIM)
	# the game's C: machine-written, large; its warnings are the decompiler's to fix, not the port's
	add_library(${target}_c STATIC ${game_sources} ${translated_sources} ${leaders_c}
		${GENESIS_RUNTIME_DIR}/game/game_runtime.c)
	target_include_directories(${target}_c PUBLIC ${PORT_C_DIR} ${GENESIS_RUNTIME_DIR})
	target_link_libraries(${target}_c PUBLIC md_machine)
	if(NOT MSVC)
		target_compile_options(${target}_c PRIVATE -w -fwrapv -O1)
	endif()
	if(PORT_Z80_DIR)
		if(NOT PORT_Z80_TIMING)
			message(FATAL_ERROR "Z80_DIR goes with Z80_TIMING (decompile_z80.py's _timing.txt): the C keeps its time")
		endif()
		set(z80_timing_c ${CMAKE_CURRENT_BINARY_DIR}/${target}_z80_timing.c)
		add_custom_command(OUTPUT ${z80_timing_c}
			COMMAND Python3::Interpreter ${GENESIS_PORT_DIR}/text_c.py z80_timing_text ${PORT_Z80_TIMING} ${z80_timing_c}
			DEPENDS ${GENESIS_PORT_DIR}/text_c.py ${PORT_Z80_TIMING}
			VERBATIM)
		file(GLOB z80_sources CONFIGURE_DEPENDS ${PORT_Z80_DIR}/*.c)
		genesis_port_merged(z80_sources ${PORT_Z80_DIR} ${CMAKE_CURRENT_BINARY_DIR}/${target}_merged_z80)
		target_sources(${target}_c PRIVATE ${z80_sources} ${z80_timing_c})
		target_include_directories(${target}_c PRIVATE ${PORT_Z80_DIR} ${GENESIS_RUNTIME_DIR}/z80)
	endif()

	add_executable(${target} WIN32
		${GENESIS_PORT_DIR}/src/port_main.c
		${GENESIS_PORT_DIR}/src/port_config.c
		${PORT_GAME})
	target_include_directories(${target} PRIVATE ${GENESIS_PORT_DIR}/src ${GENESIS_RUNTIME_DIR})
	target_link_libraries(${target} PRIVATE ${target}_c md_machine SDL3::SDL3)
	set_target_properties(${target} PROPERTIES C_STANDARD 11 C_EXTENSIONS ON)
	if(PORT_Z80_DIR)
		target_compile_definitions(${target} PRIVATE PORT_Z80)
	endif()
	if(WIN32)
		# SDL3.dll beside the program
		add_custom_command(TARGET ${target} POST_BUILD COMMAND ${CMAKE_COMMAND} -E copy_if_different
			$<TARGET_FILE:SDL3::SDL3> $<TARGET_FILE_DIR:${target}>)
	endif()
endfunction()
