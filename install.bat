@echo off
cd /d "%~dp0"
echo Installing TikTok AI Generator

echo 1. Checking Python installation...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python is not installed! Download it from python.org and check "Add Python to PATH" during installation.
    pause
    exit /b
)

echo 2. Creating virtual environment...
python -m venv venv
call .\venv\Scripts\activate.bat

echo 3. Installing dependencies (this may take 5-10 minutes)...
pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Installing the dependencies failed. Check the internet connection and run install.bat again.
    pause
    exit /b 1
)

echo 3b. Installing the window component (optional, the app also works in Edge without it)...
pip install "pywebview>=5.3"

set "PULL_CMD="
echo 4. Setting up Ollama...
echo Make sure you have Ollama downloaded and installed from ollama.com!

ollama --version >nul 2>&1
if errorlevel 1 goto no_ollama
echo Ollama detected!
echo The AI director works best with Qwen 3.5 27B: a 17 GB download, needs a 12 GB video card and 32 GB of RAM.
echo On a weaker PC answer N: the small Llama 3.1 (4.7 GB) will be downloaded instead.
choice /C YN /M "Download qwen3.5:27b now"
if errorlevel 2 goto small_model
ollama pull qwen3.5:27b
if errorlevel 1 set PULL_CMD=ollama pull qwen3.5:27b
goto ollama_done
:small_model
ollama pull llama3.1
if errorlevel 1 set PULL_CMD=ollama pull llama3.1
goto ollama_done
:no_ollama
echo [WARNING] Ollama is not installed or not running.
echo Please install it from ollama.com, open a new command prompt, and run: ollama pull qwen3.5:27b
echo (or, on a weaker PC, the small model: ollama pull llama3.1)
:ollama_done
echo.
if defined PULL_CMD (
    echo [ERROR] The model was not downloaded. Ollama must be running: start the Ollama app, wait for its icon in the tray,
    echo then open a new command prompt and retry: %PULL_CMD%
    echo The rest of the program is installed. You can launch it via run_tiktok_ai.bat after the model is downloaded.
    pause
    exit /b 1
)
echo DONE!
echo You can now launch the program via: run_tiktok_ai.bat
echo Fonts for subtitles are bundled in Assets\Fonts, no need to install them in Windows.
pause
