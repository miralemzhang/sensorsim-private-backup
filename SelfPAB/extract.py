# load conda into this shell
if [ -f "$HOME/.conda/etc/profile.d/conda.sh" ]; then
  source "$HOME/.conda/etc/profile.d/conda.sh"
else
  source /sw/external/python/anaconda3/etc/profile.d/conda.sh
fi

# activate your env
conda activate selfpab_h100

# sanity check
which python
python -c "import sys; print(sys.executable)"
