# nc-concatenate

Combine Fusion 360-style standalone `.nc` toolpaths into a single file with manual tool changes.

## Behavior

- Loads input `.nc` files from the `data/` directory by default
- Writes the merged program to `output.nc` by default
- Preserves manual tool-change prompts between operations

## Usage

```bash
python3 concat_nc_manual_tool_changes.py
```

Optional explicit inputs and output:

```bash
python3 concat_nc_manual_tool_changes.py data/1001.nc data/1002.nc -o custom-output.nc
```

## Notes

The repository ignores generated `.nc` files and the sample `data/` directory so machine output and local test inputs do not get committed.
