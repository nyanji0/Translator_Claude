"""Shared native error dialog used by all editor windows."""
from tkinter import messagebox


def show_error(title, message, *, parent=None):
    options = {'parent': parent} if parent is not None else {}
    return messagebox.showerror(title, message, **options)
