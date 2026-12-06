def toggle_listbox_selection(event, listbox):
    """Toggle one item on Ctrl+click without clearing other list selections."""
    index = listbox.nearest(event.y)
    if index < 0 or index >= listbox.size():
        return "break"
    if index in listbox.curselection():
        listbox.selection_clear(index)
    else:
        listbox.selection_set(index)
    listbox.activate(index)
    return "break"
