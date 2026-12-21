import subprocess
import sys
import os
from pathlib import Path
from src.runtime_logs import setup_runtime_logs

def run_app():
    """
    Runs the Desktop (CustomTkinter) application.
    """
    # The command to run the Desktop GUI as a module
    setup_runtime_logs(capture_console=True)
    command = [sys.executable, "-m", "src.gui"]

    print(f"Starting TRPG-Trans-Local Desktop GUI...")
    print(f"Command: {' '.join(command)}")
    print(f"Please wait for the window to appear.\n")

    try:
        # Use Popen and redirect stderr to stdout so errors are visible in the terminal
        process = subprocess.Popen(command, stderr=subprocess.STDOUT, cwd=Path(__file__).resolve().parent)

        print(f"Application is running (PID: {process.pid})")
        print(f"Press Ctrl+C in this terminal to stop the application.\n")

        # Keep the parent process alive while the GUI process is running
        code = process.wait()
        print(f'Application exited (code: {code})')

    except KeyboardInterrupt:
        print("\n\nApplication interrupted by user. Shutting down...")
        process.terminate()
        print("👋 Goodbye!")
    except Exception as e:
        print(f"\n❌ An error occurred while starting the application: {e}")
        sys.exit(1)

if __name__ == "__main__":
    run_app()
