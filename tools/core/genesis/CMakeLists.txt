# The Mega Drive (Genesis) tools: the reference (genref), built only for development, never into a game.
#
#     cmake -S tools/core/genesis -B build/genesis -G Ninja -DCMAKE_BUILD_TYPE=Release
#     cmake --build build/genesis
#
# The board is console-decomp's (tools/console/megadrive/runtime), the 68000 MAME's (konami/reference/mame/m68000,
# its handlers written from m68000.lst at build time), the sound side MAME's Z80 and PSG and ymfm's YM2612
# (tools/console/megadrive/reference/sound). MAME's and ymfm's code is BSD-3-Clause.
cmake_minimum_required(VERSION 3.20)
project(genesis_tools C CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Python3 REQUIRED COMPONENTS Interpreter)

set(GENESIS ${CMAKE_CURRENT_LIST_DIR})
set(CORE ${GENESIS}/..)
set(CONSOLE ${CORE}/../console/megadrive)
set(KONAMI_REFERENCE ${CORE}/konami/reference)
set(SYSTEM32_REFERENCE ${CORE}/system32/reference)

# the board as the program sees it
add_library(md_board STATIC ${CONSOLE}/runtime/src/machine.c ${CONSOLE}/runtime/src/vdp.c)
target_include_directories(md_board PUBLIC ${CONSOLE}/runtime/include)

# MAME's 68000: the direct handlers only (m68000_spaces.cpp stands for the others)
set(M68000 ${KONAMI_REFERENCE}/mame/m68000)
set(M68000_GENERATED ${CMAKE_BINARY_DIR}/generated/cpu/m68000)
set(M68000_OUTPUTS "")
foreach(PART header:m68000-head.h decode:m68000-decode.cpp sdf:m68000-sdf.cpp sdp:m68000-sdp.cpp)
	string(REPLACE ":" ";" PART "${PART}")
	list(GET PART 0 MODE)
	list(GET PART 1 FILE)
	add_custom_command(OUTPUT ${M68000_GENERATED}/${FILE}
		COMMAND ${CMAKE_COMMAND} -E make_directory ${M68000_GENERATED}
		COMMAND Python3::Interpreter ${M68000}/m68000gen.py ${MODE} ${M68000}/m68000.lst ${M68000_GENERATED}/${FILE}
		DEPENDS ${M68000}/m68000gen.py ${M68000}/m68000.lst
		VERBATIM)
	list(APPEND M68000_OUTPUTS ${M68000_GENERATED}/${FILE})
endforeach()
add_library(md_m68000 STATIC ${M68000}/m68000.cpp ${M68000}/m68kdasm.cpp ${KONAMI_REFERENCE}/m68000_spaces.cpp
	${M68000_OUTPUTS})
target_include_directories(md_m68000 PUBLIC ${KONAMI_REFERENCE}/stub ${M68000} ${M68000_GENERATED})

# the sound side
set(Z80 ${SYSTEM32_REFERENCE}/mame/z80)
set(Z80_STEPS ${CMAKE_BINARY_DIR}/generated/cpu/z80/z80.hxx)
add_custom_command(OUTPUT ${Z80_STEPS}
	COMMAND ${CMAKE_COMMAND} -E make_directory ${CMAKE_BINARY_DIR}/generated/cpu/z80
	COMMAND Python3::Interpreter ${Z80}/z80make.py z80 ${Z80}/z80.lst ${Z80_STEPS}
	DEPENDS ${Z80}/z80make.py ${Z80}/z80.lst
	VERBATIM)
add_library(md_sound STATIC ${CONSOLE}/reference/sound/mdsound.cpp ${SYSTEM32_REFERENCE}/ymfm/ymfm_opn.cpp
	${SYSTEM32_REFERENCE}/ymfm/ymfm_adpcm.cpp ${SYSTEM32_REFERENCE}/ymfm/ymfm_ssg.cpp ${Z80_STEPS})
target_include_directories(md_sound PUBLIC ${CONSOLE}/reference/sound
	PRIVATE ${KONAMI_REFERENCE}/sound ${SYSTEM32_REFERENCE}/ymfm ${Z80} ${CMAKE_BINARY_DIR}/generated
		${CONSOLE}/reference/mame/sound)
target_link_libraries(md_sound PUBLIC md_board)

# the machine: the board, the 68000 and the lazy model (runtime/md_machine.cpp)
add_library(md_machine STATIC ${GENESIS}/runtime/md_machine.cpp)
target_include_directories(md_machine PUBLIC ${GENESIS}/runtime)
target_link_libraries(md_machine PUBLIC md_m68000 md_sound md_board)

add_executable(genref ${GENESIS}/reference/genref.cpp)
target_link_libraries(genref PRIVATE md_machine)
set_target_properties(genref PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/../bin)

# MAME's 68000 one instruction at a time from given states (m68000/timing.py's and the lift's oracle)
# genref with a game's translated instructions (tools/core/genesis/translate_68000.py's output, never committed):
# -DGENESIS_TRANSLATED=<its directory> builds genref_translated, which runs them with --translated
if(GENESIS_TRANSLATED)
	file(GLOB TRANSLATED_SOURCES ${GENESIS_TRANSLATED}/*.c)
	add_executable(genref_translated ${GENESIS}/reference/genref.cpp ${TRANSLATED_SOURCES})
	target_compile_definitions(genref_translated PRIVATE GENESIS_TRANSLATED)
	target_link_libraries(genref_translated PRIVATE md_machine)
	set_source_files_properties(${TRANSLATED_SOURCES} PROPERTIES COMPILE_OPTIONS "-O1;-w")
	set_target_properties(genref_translated PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/../bin)
endif()

# genref with a game's readable C (tools/core/genesis/decompile_genesis.py's output, never committed) and its translated
# instructions (for the functions the C does not have): -DGENESIS_READABLE=<the C's directory>
# -DGENESIS_TRANSLATED=<the translated instructions' directory> builds genref_readable, which runs it with --readable
if(GENESIS_READABLE)
	file(GLOB_RECURSE READABLE_SOURCES ${GENESIS_READABLE}/*.c)
	file(GLOB READABLE_TRANSLATED ${GENESIS_TRANSLATED}/*.c)
	add_executable(genref_readable ${GENESIS}/reference/genref.cpp ${GENESIS}/runtime/game/game_runtime.c
		${READABLE_SOURCES} ${READABLE_TRANSLATED})
	target_compile_definitions(genref_readable PRIVATE GENESIS_READABLE)
	target_include_directories(genref_readable PRIVATE ${GENESIS_READABLE} ${GENESIS}/runtime)
	target_link_libraries(genref_readable PRIVATE md_machine)
	set_source_files_properties(${READABLE_SOURCES} ${READABLE_TRANSLATED} PROPERTIES COMPILE_OPTIONS "-O1;-w")
	set_target_properties(genref_readable PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/../bin)
	# the whole game as C: the Z80's program too (-DGENESIS_Z80, as genref_z80 takes it)
	if(GENESIS_Z80)
		file(GLOB READABLE_Z80_SOURCES ${GENESIS_Z80}/*.c)
		target_sources(genref_readable PRIVATE ${READABLE_Z80_SOURCES})
		target_compile_definitions(genref_readable PRIVATE GENESIS_Z80)
		target_include_directories(genref_readable PRIVATE ${GENESIS_Z80} ${GENESIS}/runtime/z80)
		set_source_files_properties(${READABLE_Z80_SOURCES} PROPERTIES COMPILE_OPTIONS "-O1;-w")
	endif()
endif()

# genref with a game's Z80 program as C (tools/core/genesis/decompile_z80.py's output, never committed):
# -DGENESIS_Z80=<the C's directory> builds genref_z80, which runs it in place of the Z80's core where the Z80's RAM
# holds that program (the 68000 stays the reference's)
if(GENESIS_Z80)
	file(GLOB Z80_SOURCES ${GENESIS_Z80}/*.c)
	add_executable(genref_z80 ${GENESIS}/reference/genref.cpp ${Z80_SOURCES})
	target_compile_definitions(genref_z80 PRIVATE GENESIS_Z80)
	target_include_directories(genref_z80 PRIVATE ${GENESIS_Z80} ${GENESIS}/runtime/z80)
	target_link_libraries(genref_z80 PRIVATE md_machine)
	set_source_files_properties(${Z80_SOURCES} PROPERTIES COMPILE_OPTIONS "-O1;-w")
	set_target_properties(genref_z80 PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/../bin)
endif()

add_executable(oracle_m68k_step ${KONAMI_REFERENCE}/oracle_m68k_step.cpp)
target_link_libraries(oracle_m68k_step PRIVATE md_m68000)
set_target_properties(oracle_m68k_step PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/../bin)
