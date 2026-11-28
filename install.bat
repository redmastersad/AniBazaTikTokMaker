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

echo 3b. Installing the window component (optional, the app also works in Edge without it)...
pip install "pywebview>=5.3"

echo 4. Setting up Ollama...
echo Make sure you have Ollama downloaded and installed from ollama.com!

ollama --version >nul 2>&1
if %errorlevel% equ 0 (
    echo The default AI model is the local Qwen 27B named "qwen-uncensored" (it must already be in "ollama list").
    echo Ollama detected! Downloading the small spare model Llama 3.1 (this is a 4.7GB download and may take a while)...
    ollama pull llama3.1
) else (
    echo [WARNING] Ollama is not installed or not running. 
    echo Please install it from ollama.com, open a new command prompt, and run: ollama pull llama3.1
)

echo.
echo DONE!
echo You can now launch the program via: run_tiktok_ai.bat
echo Fonts for subtitles are bundled in Assets\Fonts, no need to install them in Windows.
pause
