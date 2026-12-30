@echo off
rem Build LTX GIF Tool (Windows)
rem Requirements: Python 3.12+; pip install pillow tkinterdnd2 pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "LTX-GIF-Tool" --icon "assets\gif-tool.ico" --add-data "assets\gif-tool.png;." --hidden-import closeup --hidden-import tkinterdnd2 --hidden-import PIL --hidden-import PIL.Image --hidden-import PIL.ImageFilter --hidden-import PIL.ImageEnhance --hidden-import PIL.ImageDraw --hidden-import PIL.ImageFont gif-tool.py
echo BUILD_DONE