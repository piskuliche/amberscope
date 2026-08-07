@ECHO OFF

REM Dispatcher batch file for the three amberscope Sphinx guides (user, admin, dev).
REM Each guide is its own Sphinx project with its own conf.py; this fans a few
REM convenience targets out to `sphinx-build` per guide. CI calls `sphinx-build`
REM directly and does not use this file.

pushd %~dp0

if "%SPHINXBUILD%" == "" (
	set SPHINXBUILD=sphinx-build
)
set BUILDDIR=build

%SPHINXBUILD% >NUL 2>NUL
if errorlevel 9009 (
	echo.
	echo.The 'sphinx-build' command was not found. Install it with:
	echo.  pip install -e ".[docs]"
	exit /b 1
)

if "%1" == "" goto help
if "%1" == "help" goto help
if "%1" == "user" goto user
if "%1" == "admin" goto admin
if "%1" == "dev" goto dev
if "%1" == "all" goto all
if "%1" == "clean" goto clean
goto help

:help
echo.Targets:
echo.  make user   - build the User Guide only (does not import amberscope)
echo.  make admin  - build the Admin Guide only (does not import amberscope)
echo.  make dev    - build the Dev Guide (imports amberscope; heavier build)
echo.  make all    - build all three guides
echo.  make clean  - remove docs/build/
goto end

:user
%SPHINXBUILD% -b html user "%BUILDDIR%\user" %SPHINXOPTS% %O%
goto end

:admin
%SPHINXBUILD% -b html admin "%BUILDDIR%\admin" %SPHINXOPTS% %O%
goto end

:dev
%SPHINXBUILD% -b html dev "%BUILDDIR%\dev" %SPHINXOPTS% %O%
goto end

:all
%SPHINXBUILD% -b html user "%BUILDDIR%\user" %SPHINXOPTS% %O%
%SPHINXBUILD% -b html admin "%BUILDDIR%\admin" %SPHINXOPTS% %O%
%SPHINXBUILD% -b html dev "%BUILDDIR%\dev" %SPHINXOPTS% %O%
goto end

:clean
rmdir /s /q "%BUILDDIR%"
goto end

:end
popd
