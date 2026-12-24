cmake_minimum_required(VERSION 3.24)
project(terrain_water_nays LANGUAGES Fortran)

if(NOT CMAKE_Fortran_COMPILER_ID STREQUAL "GNU")
  message(FATAL_ERROR "This evaluation requires GNU Fortran.")
endif()
if(NOT IS_DIRECTORY "${NAYS2DH_SOURCE}")
  message(FATAL_ERROR "Set NAYS2DH_SOURCE to the pinned source checkout.")
endif()

find_package(HDF5 1.12 REQUIRED CONFIG)
if(TARGET hdf5-shared AND NOT TARGET hdf5::hdf5-shared)
  add_library(hdf5::hdf5-shared ALIAS hdf5-shared)
endif()

set(CMAKE_INSTALL_RPATH_USE_LINK_PATH TRUE)
if(APPLE)
  set(CMAKE_INSTALL_RPATH "@loader_path/../lib")
elseif(UNIX)
  set(CMAKE_INSTALL_RPATH "$ORIGIN/../lib")
endif()
find_package(iriclib 4 CONFIG REQUIRED)

file(READ "${NAYS2DH_SOURCE}/src/Nays2DH.f90" solver)
foreach(original IN ITEMS "icount = nargs()" "CALL GETARG (1, condFile, istatus)")
  string(FIND "${solver}" "${original}" position)
  if(position EQUAL -1)
    message(FATAL_ERROR "Expected pinned-source command-line call not found: ${original}")
  endif()
endforeach()
string(REPLACE "icount = nargs()" "icount = command_argument_count() + 1" solver "${solver}")
string(REPLACE "CALL GETARG (1, condFile, istatus)"
  "CALL GET_COMMAND_ARGUMENT (1, condFile, STATUS=istatus)" solver "${solver}")
set(portable_solver "${CMAKE_CURRENT_BINARY_DIR}/Nays2DH-portable.f90")
file(WRITE "${portable_solver}"
  "! Local portability changes: standard Fortran command-line intrinsics.\n${solver}")

add_executable(terrain-water-nays "${portable_solver}")

function(replace_once variable needle replacement)
  string(FIND "${${variable}}" "${needle}" position)
  if(position EQUAL -1)
    message(FATAL_ERROR "Pinned-source audit hook not found: ${needle}")
  endif()
  string(LENGTH "${needle}" length)
  math(EXPR after "${position} + ${length}")
  string(SUBSTRING "${${variable}}" ${after} -1 tail)
  string(FIND "${tail}" "${needle}" duplicate)
  if(NOT duplicate EQUAL -1)
    message(FATAL_ERROR "Pinned-source audit hook is ambiguous: ${needle}")
  endif()
  string(REPLACE "${needle}" "${replacement}" updated "${${variable}}")
  set(${variable} "${updated}" PARENT_SCOPE)
endfunction()

file(READ "${CMAKE_CURRENT_SOURCE_DIR}/audit.f90" observer)
replace_once(solver "Program Shimizu"
  "${observer}\nProgram Shimizu\n  use terrain_water_audit")
replace_once(solver "! ------------- Time loop -------------"
  "call audit_initialize(wf, slambda, j_bank, j_conf, j_mix)\n! ------------- Time loop -------------")
replace_once(solver "      if ( icount == 0.or.mod(icount,kmod) == 0 ) then"
  "      if ( icount == 0.or.mod(icount,kmod) == 0.or.audit_at_end() ) then")
replace_once(solver "     call vegetation_height"
  "     call audit_record(icount == 0 .or. mod(icount,kmod) == 0)\n     call vegetation_height")
replace_once(solver "     call hcal( errmax, err, lcount, alh, qc_ave, hs_ave )"
  "     call hcal( errmax, err, lcount, alh, qc_ave, hs_ave )\n     call audit_water_flux()")
replace_once(solver "              call qsucal( wf, rsgd )"
  "              call qsucal( wf, rsgd )\n              call audit_pickup()")
replace_once(solver "              if( jrep==0 ) call upstream_c( ycn, ycb, wf, qsu, usta )"
  "              if (audit_prescribed) then\n                call audit_suspended_boundary()\n                call cbcal(ycn, ycb, hs, wf, usta)\n              else\n                if( jrep==0 ) call upstream_c( ycn, ycb, wf, qsu, usta )\n              endif")
replace_once(solver "              call c_transport(wf,dsmt)"
  "              call c_transport(wf,dsmt)\n              call audit_suspended_flux()")
replace_once(solver "              if(j_qbqs == 1) then"
  "              call audit_bedload_flux()\n              if(j_qbqs == 1) then")
set(audited_solver "${CMAKE_CURRENT_BINARY_DIR}/Nays2DH-audited.f90")
file(WRITE "${audited_solver}"
  "! Local benchmark instrumentation and explicit experimental forcing; not the stock solver.\n${solver}")
add_executable(terrain-water-nays-audit "${audited_solver}")
foreach(target IN ITEMS terrain-water-nays terrain-water-nays-audit)
  set(modules "${CMAKE_CURRENT_BINARY_DIR}/${target}-modules")
  file(MAKE_DIRECTORY "${modules}")
  set_target_properties(${target} PROPERTIES Fortran_MODULE_DIRECTORY "${modules}")
  target_include_directories(${target} PRIVATE "${modules}")
  target_compile_options(${target} PRIVATE -ffree-line-length-none)
  target_link_libraries(${target} PRIVATE iriclib::iriclib)
  install(TARGETS ${target} RUNTIME DESTINATION bin)
endforeach()
