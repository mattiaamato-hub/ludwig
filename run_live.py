"""Capture audio using the same workers, publisher, D-REX and OSC as WAV."""
def main():
    from live_runner import main as run
    return run(capture=True)


if __name__ == "__main__":
    main()
