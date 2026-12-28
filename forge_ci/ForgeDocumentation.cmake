include_guard(GLOBAL)

function(forge_enforce_documentation target)
  if(NOT CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_SOURCE_DIR)
    return()
  endif()
  cmake_parse_arguments(DOC "" "PROFILE;PYTHON" "" ${ARGN})
  if(NOT DOC_PYTHON)
    find_package(Python3 3.11 REQUIRED COMPONENTS Interpreter)
    set(DOC_PYTHON "${Python3_EXECUTABLE}")
  endif()
  if(DOC_PROFILE)
    set(profile --profile "${DOC_PROFILE}")
  else()
    set(profile "")
  endif()
  if(CMAKE_CURRENT_BINARY_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
    message(FATAL_ERROR "Forge documentation requires an out-of-source build")
  endif()
  if(NOT TARGET forge_documentation)
    add_custom_target(forge_documentation
      COMMAND "${DOC_PYTHON}" -m forge_ci.native_docs
        --root "${CMAKE_SOURCE_DIR}"
        --output "${CMAKE_BINARY_DIR}/forge-documentation" ${profile}
      WORKING_DIRECTORY "${CMAKE_SOURCE_DIR}"
      COMMENT "Checking native documentation"
      VERBATIM)
  endif()
  add_dependencies("${target}" forge_documentation)
endfunction()
