import { mount } from 'svelte';
import CounterPreview from './CounterPreview.svelte';
import './global.css';

mount(CounterPreview, { target: document.getElementById('app')! });
